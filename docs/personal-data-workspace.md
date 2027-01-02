# Personal data workspace

[Paper Trading](paper-trading.md) connects Markets offers to their checks,
trigger versions, simulated purchases and incident history.

The remembered owner login covers Markets, Games, Paper Trading, Admin, collection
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
and Paper Trading unchanged. A fee override cannot qualify a quote for purchase.

Choose **Ranked EV** for offers that qualify under the live thresholds and
recently ended ranked quotes labeled **Last seen**. Expand a bet to compare
its other venue quotes. Open a quote for its acquisition, reference odds, fee,
cashflow and saved source evidence. Use Diagnostics for Men’s D1 coverage and
job details.

**Fair odds** shows each sportsbook’s own two prices and the no-vig
calculation. **Quote times** distinguishes source, receipt and check times
in UTC. A blank side means that price was not retained at that book. A
better price elsewhere cannot supply its missing opposite. **View game**
uses the selected event and start time, including for a rematch.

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

Choose a venue’s **View math** to check which sportsbook supplied the fair
estimate. The best prices on each side of the game can come from different
books. In **Price history**, open **Recorded prices** and choose a time to
inspect that exact saved revision. The link preserves the game’s occurrence
and filters. **Paper history** on Kalshi and Polymarket opens the offer’s
attempts. For quotes older than six days it starts on the receipt’s UTC date.
If the check crossed midnight, widen the date range. Opening a saved price
does not request a new verification.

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

## Data-flow audit

In **Admin → Investigation tools**, open **Quote trace**. Filter
incoming receipts by time, source, and disposition. Open a receipt to see which
working rows it changed and what was rejected, missing, or still pending.
**Trace this offer revision** in the Dashboard quote inspector opens the audit
at that revision. **Export report** downloads the report currently shown for the
selected page. Missing receipt or browser evidence is shown as a gap.

## Paper Trading

Open **Paper Trading** at `/paper-trading`, or use **Paper history** on
a Markets quote to keep the exact offer. Check owner status, collection,
worker and last update before interpreting missing activity. Simulation starts
automatically on a new installation with active collection. Use **Admin →
Preferences** for the persistent switch. **Enable**
confirms future rules and possible sportsbook charges. **Stop Paper Trading**
blocks new work. Previously purchased simulations can still grade or change.
An active earlier policy has its own Stop. No page load starts or stops it.

Use **Offers** for eligible lines, **Audit** for every recorded positive and
its progress through the checks, **Decisions** for the
choice among lines, **Trades** for simulated fills and **Results** for
performance. Select a game entry for the exact attempt, then choose **Fair odds**,
**Trade details** for a fill, or **Timeline** to reach its Support record.
Use the named return action on a phone. Open the date summary to select
inclusive UTC dates across the full retained reviewer
history. Use **Settings** to preview and apply future changes. Filters never
change trading. See [Paper Trading](paper-trading.md) for the inclusion
clocks, default rules and recovery procedure.

**Admin → Support** finds exact original records, earlier policies, delivery
faults and recovery exports. [Evidence guide](paper-support.md)

## Collection controls

Open the collection status in the top bar to see the last odds receipt, next
scheduled pull, a current problem if one exists, and the link to controls.
Stop, Resume and source Pause use committed authority and accounting guards.
**Admin** shows Collection, Paper Trading and up to three distinct recent issues.
Open **Paper Trading controls** for simulation settings and Stop.
**Collection controls** and active **Novig Paper controls** open their separate Stop actions.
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
old general score bookmarks open Paper Trading. Saved game, quote and replay
links retain their exact evidence selection. Legacy `/research` links carrying
both `id` and `revision` open retained checkpoint evidence. Exact campaign,
period and ticket links open Support. Unsupported actions are retired.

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
