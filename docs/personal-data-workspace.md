# Personal data workspace

The remembered owner login covers Dashboard, Data, Experiments, collection
controls, evidence downloads and APIs. [Open Predict](https://predict.dock108.dev/)

## Dashboard

Dashboard opens **Upcoming markets** for the next 24 hours. Exact bets that meet
the applied size, price and evidence requirements lead in EV order, including
negative EV. Remaining markets show their current venue price and any current
exact fair odds when available. An expired captured price is marked **Saved price**,
and unranked rows show **EV unavailable**. A separate list includes known
scheduled games without venue offers. Sport and Game time filters also apply to this list.

Choose **Ranked EV** for offers that qualify under the live thresholds and
recently ended ranked quotes labeled **Last seen**. Expand a bet to compare
its other venue quotes. Open a quote for its acquisition, reference odds, fee,
cashflow and saved source evidence. Use Diagnostics for Men’s D1 coverage and
job details.

The open Dashboard listens for update notices for the selected sport and bet
type. The board polls the published worktable. An open quote or Follow can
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

## Data

- **Upcoming games** groups current main lines by game. Search by team or
  narrow by sport and start time. **More filters** contains the game date,
  market, and American odds range. Open a game for alternate lines and exact
  evidence.
- **Market history** shows saved game and market rows. Filter by date, sport,
  game, source, venue or market. Open a quote for its normalized record and
  follow **Odds pulls** or **Captures** for the supporting collection evidence.
- **Game scores** shows sporting results and their retained source evidence.
- **Diagnostics** contains the PostgreSQL table browser and Men’s D1
  reconciliation, including recorded evidence decisions.

These pages and their exports read stored evidence. If the SQL quote archive
fails verification, the exact market and odds pull still show the available
scope, pull and receipt details with an archive-integrity status. Offers,
calculations and exports that depend on that snapshot are unavailable. When
original provider bytes fail verification, available normalized and Experiment
records remain visible. An original download requires the verified exact bytes.

## Dashboard refresh

Dashboard reads one published board for the current modeled stake. Sport,
bet type, venue, odds, time and pagination select rows from that same version.
Changing the modeled stake can require a new publication. A delayed
publication keeps the last completed board and its time visible for up to
150 seconds from publication. Once that board expires, Dashboard waits for an
updated board. Follow checks the selected quote when updates arrive.

## Data-flow audit

In **Settings**, expand **Diagnostics** and open **Data-flow audit**. Filter
incoming receipts by time, source, and disposition. Open a receipt to see which
working rows it changed and what was rejected, missing, or still pending.
**Trace this offer revision** in the Dashboard quote inspector opens the audit
at that revision. **Export report** downloads the report currently shown for the
selected page. Missing receipt or browser evidence is shown as a gap.

## Experiments

Experiments opens paper trades for the selected campaign. The ledger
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

**Open experiment audit** shows first decisions, including games skipped for
missing evidence or a missed deadline. The same view is where an active
experiment can be revised or ended. An ended campaign’s trades remain
available from the experiment selector. **Create experiment** takes a name
and date range and displays the campaign rules before starting.
[Official liquidity rules](paper-experiments.md#win-25-official-liquidity)

## Collection controls

Open the collection status in the top bar to see the last odds receipt, next
scheduled pull, a current problem if one exists, and the link to controls.
Stop, Resume and source Pause use committed authority and accounting guards.
The Settings view keeps the acknowledged control state until a fresh operating
status read replaces it. If that read fails, Settings dates the displayed
collection status and disables its controls. Schedule and storage readings can
finish independently.
Current collection problems, actionable credits and holds, and fee treatment
are on the controls page. Diagnostics holds job history, storage, reference
inventory and operating records. The collection schedule continues with the
browser closed. Dates use Eastern game-day boundaries.

### Fee assumption

Current calculations include modeled fees by default. The Include fees switch
in Settings lets you compare with a zero-fee scenario. Dashboard uses the exact
Novig market's pregame taker rate for supported straight trades. Changes revalue
stored prices under the new fee revision. Saved evidence retains its recorded
assumption.

## Bookmarks and preserved capabilities

EV and Opportunities open Dashboard. Browse Odds, Odds, Raw Inputs and saved
game or replay links open Data. Legacy `/research` links carrying both `id`
and `revision` open **Data → Checkpoints** with that identity. Other research
links carrying campaign, run, result or trade context open **Experiments**.
Old Admin links for usage and sources open **Settings**, and the database link
opens **Data → Diagnostics → Tables**. The T−10 trail still has its own
bookmark at `/admin?section=t-10`. [Architecture](architecture.md#http-surfaces)

## Active provider and ten sportsbook references

SportsGameOdds supplies the current selection. The selected reference books
are FanDuel, DraftKings, BetMGM, Caesars, BetRivers, Hard Rock Bet,
Bookmaker.eu, BetOnline, Bovada and William Hill. Kalshi, Polymarket US, Novig
and Prophet Exchange are the four prediction-market venues. Coverage varies
by game and market. The captured probability policy identifies which eligible
reference prices were used. Data keeps historical books and source identities.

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
