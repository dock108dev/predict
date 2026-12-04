# Personal data workspace

The remembered owner login covers Dashboard, Data, Experiments, collection
controls, evidence downloads and APIs. [Open Predict](https://predict.dock108.dev/)

## Dashboard

Dashboard opens **Upcoming markets** for the next 24 hours. Exact bets that meet
the applied size, price and evidence requirements lead in EV order, including
negative EV. Remaining markets show their current venue price and any current
exact fair odds when available. An expired captured price is marked **Saved price**,
and unranked rows show **EV unavailable**. A separate list includes known
scheduled games without venue offers. Sport and Game filters also apply to this list.

Choose **Ranked EV** for offers that qualify under the live thresholds and
recently ended ranked quotes labeled **Last seen**. Expand a bet to compare
its other venue quotes. Open a quote for its acquisition, reference odds, fee,
cashflow and saved source evidence. Use Diagnostics for Men’s D1 coverage and
job details.

With Venue set to **Novig**, the open Dashboard receives update notices for
the selected sport and bet type. A notice causes a read of committed prices.
If the stream drops, the board keeps polling and reconnects. The saved pull and
native book clocks remain available in the quote inspector during reconnect.
The stream follows committed storage and incurs no provider calls from the page.
Open a fresh ranked native offer to model a $25, $50 or $100 net win at its
posted ask. The inspector shows the required stake and displayed liquidity at
that price, including a shortage when the target exceeds supported size.

## Data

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

## Experiments

Experiments opens **All trades** for the selected campaign. Open a trade in the
ledger to inspect it while keeping your filters and place. **By day** shows
campaign P/L and lets you open a date. The active-rule summary sits near Edit.
Expected paper profit uses the frozen entry EV for each selected trade.
Expected ROI divides that
profit by all selected stake. The realized ROI denominator uses graded stake.
P/L vs expected compares realized profit with the entry expectation for those
same graded trades.

Open **Games and coverage** to filter for missing finals, missed captures or
zero qualifying trades. **History & evidence** holds snapshots, exports and
raw evidence. A current result can change as grades arrive. Saved snapshots
open with their own IDs and clocks.

New experiments can use the reconciled Men's Division I slate or tracked
T−10 captures from all six supported leagues (NFL, NCAAF, NBA, NCAAB, MLB and
NHL). Choose dates, eligible markets, minimum EV, fixed-profit or Kelly sizing,
and Best or All venue portfolios. The spreads and totals filter includes main
lines and can admit verified alternate lines below an exclusive American odds
cutoff. The cutoff applies only to alternates. The Games view can show started
games without a usable final. The fixed capture, reference and fee policies are
displayed with the editable choices. Results stay paper only. Exact legacy run
links still open saved evidence.
[Paper experiment rules](paper-experiments.md)

**Win $25 · Official Liquidity · Dec 3, 7:50 PM ET** is the active campaign.
**First paper decisions** shows the first outcome from each eligible protected
checkpoint as the collector commits it. The panel can show overlapping targets
together and links their evidence. **All trades**, **By day**, and **History &
evidence** show the independent daily replay, grading, and saved exports.
An outcome recovered by a later replay keeps its original first-decision status.
[Official liquidity rules](paper-experiments.md#win-25-official-liquidity)

## Collection controls

Open the collection status in the top bar to see the last odds receipt, next
scheduled pull, a current problem if one exists, and the link to controls.
Stop, Resume and source Pause use committed authority and accounting guards.
The Settings view keeps the acknowledged control state until a fresh operating
status read replaces it. Schedule and storage readings can finish independently.
Current collection problems, actionable credits and holds, and fee treatment
are on the controls page. Diagnostics holds job history, storage, reference
inventory and operating records. The collection schedule continues with the
browser closed. Dates use Eastern game-day boundaries.

### Fee assumption

The Include fees switch controls new current calculations. With it off, the
model assumes zero modeled fees. Turning it on uses the existing fee models
and applicability evidence. Changes revalue stored prices under the new fee
revision. Saved evidence retains its recorded assumption.

## Bookmarks and preserved capabilities

EV and Opportunities open Dashboard. Browse Odds, Odds, Raw Inputs and saved
game or replay links open Data. An exact legacy experiment or result link
opens Experiments with its pinned inputs. Retired standalone pages identify
the workspace destinations. [Architecture](architecture.md)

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
