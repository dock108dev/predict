# Personal data workspace

[Paper Trading](paper-trading.md) connects Markets offers to their checks,
trigger versions, simulated purchases and incident history.

The remembered owner login covers Markets, Games, Experiments, Admin, collection
controls, evidence downloads and APIs. [Open Predict](https://predict.dock108.dev/)

<a id="dashboard"></a>

## Markets

Dashboard opens **Upcoming markets** for the next 24 hours. Exact bets that meet
the applied size, price and evidence requirements lead in EV order, including
negative EV. Remaining markets show their current venue price and any current
exact fair odds when available. An expired captured price is marked **Saved price**,
and missing valuations show **EV unavailable**. A separate list includes known
scheduled games without venue offers. Sport and Game time filters also apply to this list.

**Minimum size** defaults to $1 at the best ask before fees. Four $1-payout
contracts at 25¢ meet that threshold. A smaller amount such as $0.9975 falls
below it even if the next level has ample size. Upcoming keeps those prices
visible with the exclusion. Ranked EV requires a known amount that meets the
minimum, eligible odds and a current valuation. These screens work with no
experiment running. Changing the minimum leaves paper rules unchanged.

For stake-based comparisons such as Novig, the default calculation still
requires $25 at the ask. When $15 is available, Upcoming distinguishes the
shortage from a missing price. A custom minimum such as $10 also selects
that stake for these comparisons.

For Kalshi and Polymarket US, **Net EV** uses the smallest legal number
of contracts that would win at least $25 after fees at the posted price.
Required capital includes entry fees. Displayed quantity is separate.
A thin quote can have a price estimate even when you cannot buy enough
contracts to reach the target. A custom preview leaves the shared estimate
and study unchanged. A fee override cannot qualify a quote for the study.

Choose **Ranked EV** for offers that qualify under the live thresholds and
recently ended ranked quotes labeled **Last seen**. Expand a bet to compare
its other venue quotes. Open a quote for its acquisition, reference odds, fee,
cashflow and saved source evidence. Use Diagnostics for Men’s D1 coverage and
job details.

The open Dashboard listens for update notices for the selected sport and bet
type. The board polls the published worktable. An open quote can
refresh its exact stored evidence as notices arrive. If the stream drops, the
board keeps polling and reconnects. The saved pull and native book clocks remain
available in the quote inspector during reconnect. These reads incur no provider
calls from the page.
Open a fresh ranked native offer to model a $25, $50 or $100 net win at its
posted ask. The inspector shows the required stake and displayed liquidity at
that price, including a shortage when the target exceeds supported size.

Open a Novig quote and choose **Verify** to compare the exact Markets quote
with fresh Novig Production and Paper prices. Verify works at any displayed
EV. The recorded EV uses the Markets stake and the fresh books show a
separate $25 net-win model using the saved fair odds. This on-demand read
creates no experiment decision or order.

<a id="data"></a>

## Games

**Games** opens upcoming main lines grouped by game. Search by team or narrow
by sport and start time. **More filters** contains the game date, market and
American odds range. Open a game for comparisons, alternate lines and exact
price evidence. **Saved prices for this game** opens retained observations for
that source occurrence. Quote inspectors retain contextual price history,
**Saved EV**, **Saved fair**, original receipts and exact quote exports.

Broad **Game scores** and **Market history** browsing are retired. Sporting
results, grades and their source evidence remain reachable from an experiment
ticket. Old exact links keep the saved offer, pull, revision and game context.
Open **Markets → offer details → Verify** to inspect a quote, adjust sizing
and export its original evidence. Closing details ends quote-specific refresh.
The board continues updating. Old Watchlist bookmarks open Markets. Legacy
saved selections stay in browser storage and cannot start tracking.

These pages and their exports read stored evidence. If the SQL quote archive
fails verification, the exact market and odds pull still show the available
scope, pull and receipt details with an archive-integrity status. Offers,
calculations and exports that depend on that snapshot are unavailable. When
original provider bytes fail verification, available normalized and Experiment
records remain visible. An original download requires the verified exact bytes.

<a id="dashboard-refresh"></a>

## Markets refresh

Dashboard reads one published board for the current modeled stake. Sport,
bet type, venue, odds, time and pagination select rows from that same version.
Changing the modeled stake can require a new publication. A delayed
publication keeps the last completed board and its time visible for up to
150 seconds from publication. Once that board expires, Dashboard waits for an
updated board. Study schedules have no effect on ranking, valuation or refresh.
Experiments owns the early and T−10 observations and their diagnostics.

## Data-flow audit

In **Admin → Investigation tools**, open **Quote trace**. Filter
incoming receipts by time, source, and disposition. Open a receipt to see which
working rows it changed and what was rejected, missing, or still pending.
**Trace this offer revision** in the Dashboard quote inspector opens the audit
at that revision. **Export report** downloads the report currently shown for the
selected page. Missing receipt or browser evidence is shown as a gap.

## Exchange availability

Open **Experiments → Availability study**. Choose **Start study** to begin a
new run. It starts off, reads fresh pregame quotes until you stop it, and
survives a restart. It cannot place an order or change a source pause.
Choose **Refresh** for the latest evidence. **Stop study** prevents new
checks and keeps the run available for inspection. Choose a previous run to
inspect its original terms.

The study asks whether the exchange still shows enough contracts to win
$25 after fees at the quoted price or better. A price qualifies when posted
odds are between −500 and +500 and after-fee expected value (EV) is at
least 3%. Both boundaries are inclusive. A quote with very little size can
qualify because the subsequent book read is how we measure size failures.
Each exchange and each exact selection has a separate history.

| Where to look | What to check |
| --- | --- |
| Results | Timely confirmations divided by **all** qualifying observations, including unanswered and stopped checks |
| Observations | Expand a selection, compare its prices and checks, or export all matching observations to CSV |
| Breakdowns | Compare sample sizes and outcomes by exchange, league, line, price, EV, time to kickoff and latency |
| Coverage | Check worker and source status and missing intervals separately from failed checks |
| Rules | Check quote eligibility, rounding, timing, fee assumptions and saved settings |

**Observations** shows one row per game, market, side and exact line across
exchanges. For example, Over 140.5 stays separate from Under 140.5 and
Over 141.5. The same team to win can appear as YES on that team or NO on
its opponent. Both checks appear under one moneyline selection.

Expand a row for the first and last sightings, highest qualifying EV and its
time, changes in price or size, and each exchange's results. **Inspect**
opens the saved evidence. Last and peak EV use the quotes at detection.
The confirmation count includes every matching check, even if several
checks used the same liquidity. Filters apply before grouping. CSV keeps
one row per observation.

For Polymarket US, **Exchange refused request (HTTP 429)** means the
study sent a request and the exchange asked it to wait. **Local cooldown**
means Predict withheld the next request. For example, the order book
might arrive just before a Dashboard request starts a pause. Without the
event listing, the study cannot verify the market or confirm the quote.
**Inspect** shows which step stopped, the request that set the wait and
when it expires. CSV keeps the cause in the `cooldown_*` columns separate
from the study's own request times. Earlier **Rate limited** results keep
their original label. A quick inconclusive result still counts as unanswered.

When a contract falls below 3% and qualifies again, its history shows the
observed drop and return times. Older records may lack a drop time. A
missing quote, an interruption in coverage or a move outside the odds
range alone cannot establish a below-3% interval.

A change in price, displayed size, fair probability or modeled economics
creates another observation. Identical refreshes do not. Losing eligibility
ends a qualifying episode. Returning to the same price after that starts
another episode. Several observations may describe the same liquidity.
A confirmation measures what the exchange displayed. There was no trade.

## Experiments

For a Main-first or Markets run, start with **Decisions**. Confirm the policy,
run ID, start time and state. A running experiment may have an overdue
verifier. Check the warning and **Diagnostics → Coverage** before interpreting
a quiet period. **Stop** applies to the current run. After an uncertain
response, use **Refresh** to read back the state before acting again.
**Study run** opens earlier runs under their saved rules. **Current study**
returns to the latest run. Review the rules before starting a new run, which
can consume credits. Navigation and inspection spend no sportsbook credits.

| Destination | What to inspect | Saved `panel` values |
| --- | --- | --- |
| Decisions | Expand a game for the timeline. Use Show games for observing games. | `decisions` or omit the panel |
| Checks | In Markets open each positive interval, then its revisions. Check history also includes contenders. | `positive` for Markets, `observations` for both |
| Trades | Search and sort purchases, then inspect entry terms, matching close and grade. | `active`, `settled` |
| Results | Compare graded outcomes, expand Cumulative values or follow a breakdown group. | `performance` |
| Diagnostics | Inspect execution, discovery, timing and missing evidence. | `results`, `sampling`, `coverage`, `breakdowns` |

Use `/experiments?view=availability&run=RUN_ID&panel=rules` for the selected
policy. Substitute the saved panel values above for other views. Use Back to
return to the originating record. **Refresh** drops pagination and the old
cutoff. `through` bounds observation IDs while grades can change. Markets
`cut` binds the opportunity list and its grades. Refresh a changed snapshot
before exporting. **Full ZIP** always includes the entire run at the stated
snapshot or download time. The CSV follows its list filters.
See [weekly evaluation](weekly-paper.md) for file joins and coverage rates.

### Reading the report

Use the run settings and read time in `context.json` when checking a ZIP.
Decisions and Discovery describe the whole run. List filters scope Checks,
Trades and the corresponding Results. Keep these units separate.

| Display | Report evidence and interpretation |
| --- | --- |
| In window / seen | Count each matched game in `measurements.games` once if `windows` or its source history includes main or both. Divide by `measurements.observed`. Comparison-only history supplies no window sample. |
| Discovery | Window `screening` counts readings. A line may repeat. Expired original books, missing pairs and other gaps leave eligibility unknown. A positive peak with gaps is a lower bound. Versions in `by_version` can overlap. |
| Markets opportunities | `market_opportunities.counts` counts positive intervals separately from revisions and attempts. Original $25 net, provisional $10 all-in risk, independent checks and execution use their own evidence. Earlier policies have no interval census. |
| Contenders and comparisons | Sum `paper.decisions[].contenders` across distinct episodes. Each episode counts once, even if pending. For the preference finding use completed comparisons only. Require verified main and alternate candidates in that same comparison. Missing roles or verdicts leave the finding incomplete. |
| Selection and purchase | A winner is a selection. Count only `status=filled` as purchased. Compare recorded exchange and sportsbook sends and replies on one attempt, then the combined verdict and separate execution book. A missing send or stale sample cannot establish an execution failure. |
| Results | `paper.portfolio.performance` compares actual and expected profit on the same wins and losses, using their all-in stake for both returns. Difference is actual less expected. Pushes, voids, pending and unresolved grades remain separate. Exposure includes open positions. Closing EV uses its own eligible matches. |

Entry EV bands use exact execution EV before display rounding, split at
3%, 5% and 10% with each threshold included in the higher band. For both
$10 policies, time from fill to the earlier recorded kickoff or sportsbook
start uses (5, 15], (15, 30] and (30, 60] minutes. Other values fall outside
the window. Earlier $25 runs use scheduled start and hour thresholds 1, 6
and 24 inclusive in the higher band. Missing inputs remain unknown.
An empty denominator has no rate. An absent independent census leaves
discovery completeness unavailable.

### Earlier campaigns

Use **Earlier campaigns** or `/experiments?view=results` for T−10 history.

**Results** compares actual and expected paper performance. **Switch experiment**
changes campaigns when more than one is available. **Ledger**
shows recorded tickets, their entry odds and stakes, and results as grades
arrive. Paper P&L and expected P&L use the same set of priced, graded trades.
Each game can link to its **T−10 trail** and saved capture. See the
[early and T−10 comparison](ev-checkpoint-experiment.md) for capture timing and
what the comparison can establish.

The December 8 campaign records paper trades during the final ten minutes
before the scheduled start. It targets $25 net win profit, requires more than
3% EV after fees, and accepts verified main lines with odds from −300 to +300.
The first qualifying decision picks the highest after-fee EV available at
that read. An earlier paper trade or a linked placed bet in the retained
journal blocks the whole game.

**Games** shows first decisions, including games skipped for
missing evidence or a missed deadline. Use **Configuration** to revise or
end an active experiment. An ended campaign’s trades remain
available from the experiment selector. **Create experiment** takes a name
and date range and displays the campaign rules before starting.
[Official liquidity rules](paper-experiments.md#win-25-official-liquidity)

For **Verified paper trading**, **Performance** starts with graded trades.
Actual and expected profit use the same wins and losses, with fees included
in stake. The sportsbook benchmark below the chart has a different population.
Only purchases with a qualifying close enter the EV comparison. Expand
**How the benchmark works** for the matching rules. **Rules** covers weighted
EV, simulated fills and the difference between skipped and unfilled quotes.

## Collection controls

Open the collection status in the top bar to see the last odds receipt, next
scheduled pull, a current problem if one exists, and the link to controls.
Stop, Resume and source Pause use committed authority and accounting guards.
**Admin** shows Collection, Novig Paper, and up to three distinct recent issues.
**Collection controls** and **Paper controls** open their respective Stop actions.
Operations keeps the acknowledged collection state until a fresh read replaces it.
If that read fails, Operations dates the last known state and disables its controls.
Open **View issue log** to review recorded failures and trace links.

Under **Investigation tools**, **Collection diagnostics** opens source jobs,
usage, holds, and storage readings as needed. **Database** opens the bounded,
owner-authenticated read-only table browser. Theme and time zone are under
**Preferences**. Collection continues with the browser closed and uses Eastern
game-day boundaries.

### Fee assumption

Current calculations include modeled fees by default. The Include fees switch
under Admin calculation controls lets you compare with a zero-fee scenario. Markets uses the exact
Novig market's pregame taker rate for supported straight trades. Changes revalue
stored prices under the new fee revision. Saved evidence retains its recorded
assumption.

## Bookmarks and preserved capabilities

EV and Opportunities open Markets. Old general history bookmarks open Games;
old general score bookmarks open Experiments. Saved game, quote and replay links
retain their exact evidence selection. Legacy `/research` links carrying both
`id` and `revision` open retained checkpoint evidence. Other research links
carrying campaign, run, result or trade context open Experiments.

`/admin` is the canonical operations entry. Old Settings URLs and fragments map
to the relevant Admin section, including collection and execution controls. The
T−10 trail remains at `/admin?section=t-10`, the data-flow audit at
`/admin?section=data-flow`, and the table browser at `/admin?section=database`.
[Architecture](architecture.md#http-surfaces)

## Active provider and ten sportsbook references

SportsGameOdds supplies the current selection. The selected reference books
are FanDuel, DraftKings, BetMGM, Caesars, BetRivers, Hard Rock Bet,
Bookmaker.eu, BetOnline, Bovada and William Hill. Kalshi, Polymarket US, Novig
and Prophet Exchange are the four prediction-market venues. Coverage varies
by game and market. The captured probability policy identifies which eligible
reference prices were used. Retained quote evidence keeps historical books and source identities.

## Authorized fresh start, November 22

After the installed retained-data journey and offline export reproduction passed,
Michael authorized clearing the development server's observed market/research
population. Active observations, retained research and source-only caches were
reset with recoverable server/Mac backups. Financial journal and provider
account/quota/reservation/hold records, login, Stop/pauses, configuration and
scheduled-slot history were preserved. No storage cap or credit limit changed.

The fresh policy uses SGO, the selected ten references and four supported trading
markets. Old bookmarks still resolve through the workspace but can report that
the old observation is no longer retained. Backups are not silently reimported.
At the time, Data and Experiments started empty and filled through normal :20/:50 discovery,
initial capture and scheduled T−10. The first post-reset T−10 was captured through the normal scheduled workflow on
November 23; the pre-reset journey remains separate verification evidence.

The November 23 snapshot migration linked 43 authentic historical captures without
provider requests. The unchanged 128 MiB research-allocation guard refused 11
additional links; their original checkpoints remain in legacy evidence. At the
installed inspection, retained bytes plus protected future-capture reservations
left approximately 0.7 MiB unreserved at the final public-site check. New captures can therefore be refused by
the existing capacity guard. No cap increase or automatic eviction was applied.
