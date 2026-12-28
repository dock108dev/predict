# Native trading offers

Dashboard trading prices and displayed books come from the official Novig,
Kalshi, Polymarket US and ProphetX APIs. SportsGameOdds supplies sportsbook
references and its existing schedule/result inputs. Its trading quotes are
retained as comparison evidence; they never replace a native price.

See the [NBA alternate priority replay](alternate-priority.md) for the
offline cost and missed-selection comparison.

## Source authority and capture policy

The collector reuses the installed transports and provider account and owns the
collection schedule. Markets and open offer details read committed data. Keep the venue receipt and execution
window, sportsbook quote and confirmation, SQL commit, and browser delivery
clocks independently visible in diagnostics.

| Source | Production shape and applicable limits |
| --- | --- |
| SportsGameOdds | The Dec 4 retained meter reported Rookie, 50 requests per minute, and 100,000 monthly objects. One returned event is one object regardless of the number of books or markets. A response costs at least one object. The ledger and observed account limits govern each request, alongside Predict's existing operating ceilings and protected reservation. The plan advertises three-minute updates and excludes Pinnacle. Use quote evidence for each book's actual clock. [Rate limits](https://sportsgameodds.com/docs/info/rate-limiting) · [Plans](https://sportsgameodds.com/pricing) · [Pinnacle entitlement](https://sportsgameodds.com/bookmakers/pinnacle-odds-api) |
| Kalshi | Size the public batch for open games from recent publication times and the receipt lifetime. Retain future rotation and lifecycle checks. The documented REST batch allows up to 100 tickers. Signed Predictions API limits use tokens per account tier. If a signed order-book stream is qualified, seed each subscription from snapshots, apply sequence-ordered deltas, and recover any gap before using the book again. [Order-book batch](https://docs.kalshi.com/api-reference/market/get-multiple-market-orderbooks) · [Account limits](https://docs.kalshi.com/getting_started/rate_limits) · [Order-book stream](https://docs.kalshi.com/websockets/orderbook-updates) |
| Polymarket US | Subscribe to every matched market in open windows, including alternates. Split the full-book stream across subscriptions on one socket and check each image against its own subscription. The retail API publishes a 25 requests per second REST limit per source IP and Cloudflare location, and the retail WebSocket documents up to 100 markets per subscription. Keep live subscriptions stable through changes to future sportsbook references. Recheck expiring live images between writes. A new connection needs a fresh full image before it can establish continuity. [Retail limits](https://docs.polymarket.us/api-reference/rate-limits) · [Market stream](https://docs.polymarket.us/api-reference/websocket/markets) |
| Novig | The public pregame path has measured HTTP cache and evidence windows. A signed `trading::read` stream supplies snapshots, sequenced changes, and lifecycle events. Read and streaming limits come from the account's `/v3/limits`. Qualifying the signed pregame path would require verified access and a live reconnect witness. [Throttling](https://docs.novig.com/api/throttling) · [Book stream](https://docs.novig.com/api/streaming/book) |
| ProphetX | The installed v4 Affiliate depth path requires a production affiliate key and verified tournament IDs. Public v1–v3 read routes are documented. Their production coverage and executable-depth evidence for Predict remain unqualified. [Affiliate market data](https://docs.prophetx.co/reference/get_v4-affiliate-get-multiple-markets) · [Public route announcement](https://docs.prophetx.co/changelog/september-23-october-7-2026-api-updates) |

Ordinary SGO reference work serves the existing active slate by next due time,
with an exact event ID as a stable tie-break. A new accepted sportsbook price
recalculates the matched venue price and size on the board. Paid dispatch uses
the existing serial collector, budget and reservation. The first and T−10
checkpoints request the same declared market and bookmaker scope for the event.
The study owns its deadlines and storage reservations for eligible games.

Data distinguishes the first saved capture inside 24 hours, the most recent
accepted material SGO observation during active collection, and the independent
T−10 capture. A newer material observation replaces the single Last seen
record for its exact event, retaining its original receipt, source clocks and
market scope. The two saved checkpoints and previous history remain immutable.
An independently observed SGO price can be useful for history with no verified
venue depth or sized EV. [SportsGameOdds events](https://sportsgameodds.com/docs/endpoints/getEvents)

In the Dec 4 audit, short venue execution windows caused some Novig prices to
arrive too late for live EV. Concurrent focused reads also returned busy
responses while a ready board existed. The exact read path shares identical
requests for the same known committed scope and keeps a single database read
lane. A failed sport scope shows a recheck while other sports keep their own
verified state. Quote age is available alongside the stored observation.

**Upcoming**, **Ranked EV** and open offer details read the latest committed prices and
calculate from the available exact reference and book. New provider observations
replace those values. The upcoming game leaves the board at kickoff or when the
schedule reports a cancellation or postponement. An explicit quote or reference
withdrawal updates that offer. Its previous values remain available as history.
The board shows the original observation time, price and size. The T−10 worker
records the matched observation in its audit and uses its separate experiment
rules to count simulated fills.

`app/collection/native_trading.py` owns discovery and book refresh. It uses the
existing native catalog parsers and exact sizing model. Discovery traverses the
configured six-league 24-hour window separately from book refresh, alternating
the nearest window with the remaining slate. Book requests group both sides of
one native market. The two-hour window prioritizes books with exact usable
references and keeps room for upcoming offers without them and the later slate.
Kalshi REST reads are batched. Each venue refreshes and publishes independently.
Upcoming Kalshi and Polymarket US occurrences get exact-kickoff catalog refreshes
to check for phase, identity and terms changes. A bounded Polymarket US
subscription uses synchronized two-sided market images for priority slugs.
Both transports follow the persisted ordering rule. Catalog discovery alone
never supplies a price. A synchronized quiet image keeps its dated display
without extending its execution deadline. In the main purchase window,
the refresh scheduler checks whether a qualified image will cover the next
read. Otherwise the market stays eligible for REST. Losing a subscription
invalidates its images, and disconnecting invalidates the whole connection.
Recovery needs fresh qualified evidence. Earlier books remain in history.
Overlapping native HTTP consumers share one in-flight receipt and enforce their
own cutoffs. Source throttles defer work.

`app/storage/native_trading.py` owns immutable native evidence revisions and
the current offer pointer. Native event/market/outcome IDs identify an offer.
Both team roles and a unique occurrence establish a canonical game link. An
exact typed source event link can explain different schedule clocks; the
original clocks and matching method remain in the evidence. Nearby timestamps
alone do not establish such a match. Existing game identifiers, source evidence
and paper checkpoint clocks are not rewritten.
Contradictory typed links, team roles and doubleheader numbers are retained as
identity rejections. A typed SGO outcome link that disagrees with the selected
side or line is recorded in the price audit as an identity conflict.

Book source time, HTTP cache-origin evidence, receive time, confirmation,
calculation time and publication time remain distinct. A later qualifying
observation can confirm an unchanged book. Rereceipts and regressing clocks
or sequences preserve the existing state. Failed REST refreshes leave the
last accepted book available. A complete exact empty book establishes zero
depth. Explicit ordered lifecycle evidence applies immediately. A new sportsbook
reference can revalue the retained book without re-dating that book. Novig's
HTTP cache origin and sequence describe receipt authority. The response's cache
lifetime still applies when validating cutoff-specific capture evidence.
[Novig public book](https://docs.novig.com/api-reference/public/get-the-order-book)

Upcoming shows the last observed ask and size, the observation time, and the
recorded EV when one is available. Reaching a quote's freshness deadline does
not trigger a browser refresh or remove those observations. The same quote can
be inspected in Data, and a paper decision without sufficient execution
evidence retains the observed inputs in Experiments. The Ranked EV view and
paper fills use their execution qualification rules at read or decision time.

An ordinary paid SportsGameOdds request uses the time left in its collection
turn for HTTP. A timeout retains any unsettled charge for reconciliation. A
response that has already arrived completes receipt and accounting work.
Native public requests release the transport when the last caller's turn ends.

The full and focused Dashboard reads count confirmed priced markets from the
same committed snapshot and decision time as the offers. A market counts once
per venue and native event when a side has current book evidence, a valid
price, and positive size. The count covers the selected sport and family across
the 24-hour horizon. Ranking, search, stake and pagination do not change this
count. A card shows the last verified count or a checking state while it awaits
new evidence. Catalog totals and collection status update with the full board.

The existing exact reference policy requires two complete trusted sportsbook
pairs at the selected signed line. The collector interleaves paced exact-event
requests for known games in the active slate with ordinary monitor pages.
The requests use the shared source controls, account and operational budgets,
and account for actual usage and outstanding holds.
They use the established bookmaker scope and bounded main-line and alternate
payloads. The same reference-refresh interval applies to the last receipt or
attempt for every active event. A successful exact result can update Last checked
while every returned side keeps its original `lastUpdatedAt`. An in-flight,
failed or incomplete refresh preserves accepted members absent explicit
availability or line changes. [SportsGameOdds events](https://sportsgameodds.com/docs/endpoints/getEvents)
New SGO admissions trigger revaluation of retained books in the affected
league. Deferred revaluations retry using the current admission clock. The reader
also checks known reference withdrawals and schedule or phase changes.

The Admin diagnostics panel includes the latest early checkpoint receipt's
working admission, SportsGameOdds refresh parse failures by stage and scope, and
the latest Novig book turn's planned, dispatched and unsent counts. A Novig book
starts its cooldown at HTTP dispatch. Catalog and pacing time can leave a market
unsent and eligible in the next permitted turn. Provider backoff still applies.
These source diagnostics describe the current worker process. The paper audit
counts outcomes for the recent decision window and retains each decision's
original disposition, including sizing failure for a qualifying board offer.

Whole-line pushes, NFL ties and unverified settlement terms do not
receive invented probabilities. Quantity and observed price can still be shown
when fees or settlement prevent EV. The saved fee-mode setting is captured with
each valuation; original native fee terms remain in the receipt.

The evidence drawer and JSON export use the saved native revision. Explicit
amount requests use the latest qualified stored book for the same native instrument,
occurrence and settlement terms, and return that book's evidence and price.
Ordinary Dashboard and export reads do not acquire source data or schedule
calculations. Native evidence has a separate 384 MiB logical allowance and the
existing whole-database storage guard. Superseded native snapshots are eligible
for rotation after five minutes, or two minutes near the native allowance.
The current pointer is eligible for rotation two hours after kickoff. Export a
native revision to retain its evidence independently. This rotation applies to
the Dashboard's native evidence tables.

## ProphetX access

The read-only Market Data API requires an affiliate API key, separately from
the trading API's access/secret pair. Its documented production base is
`https://cash.api.prophetx.co/partner`. Requests send the affiliate key in
`Authorization` without a Bearer prefix. The client allows only tournament,
event and batch-market GET endpoints. It has no order, balance or account-write
routes.

The collector reads `prophetx-market-data.json` from the existing private provider
secret directory. It contains `api_key` and a `tournaments` object mapping
configured league names to reviewed official tournament IDs. On macOS the
equivalent Keychain service is `prediction-arb.prophetx.market-data.production`,
account `read-only`. Credentials must never be included in logs or Git.

The published NFL, NBA, MLB and NHL IDs are defaults. The collector verifies
each ID in the authenticated production tournament response and retains that
receipt alongside the event roles. Configure the official NCAAF and NCAAB IDs
after checking the entitled catalog. Runtime coverage reports credential and
entitlement failures for the venue and tournament mapping gaps for each league.
Duplicate IDs across leagues and names that contradict the league are refused.
The collector keeps the strike ID and provider outcome ID together. An
expired event-status receipt triggers an exact event refresh alongside depth.
Only current scheduled-event evidence can qualify the resulting book for
pregame execution.
Available quantity is recorded in USD stake. A partial affiliate response can
establish observed liquidity. Exact settlement, applicable fees and the extent
of the available book require independent evidence before sized EV can qualify.

Sources: [ProphetX affiliate tournaments](https://docs.prophetx.co/reference/get_affiliate-get-tournaments),
[ProphetX event and tournament IDs](https://docs.prophetx.co/reference/get_affiliate-get-sport-events),
[ProphetX affiliate market data](https://docs.prophetx.co/reference/get_v4-affiliate-get-multiple-markets),
[Novig catalog and participant identity](https://docs.novig.com/api/catalog).

## Protected official replay

New decisions collected under the active Win $25 pilot can carry
`official-native-book-win25-shadow-1`. Official catalog membership supplies
the shadow candidates even when the matching SGO trading quote is absent.
The pilot keeps its existing quote selection, sizing, published results and
grades. Both policies can consume the same exact book read. The shadow records
unresolved occurrences, missing fees or references, and observed capacity with
their original source, request and receipt clocks.

The pilot stages at its own completion clock. The shadow has a separate
durable spool and immutable SQL receipt linked to the original decision and
exact SGO checkpoint by game, schedule revision and T−10 target. It finishes
within its own cutoff or records a separate disposition. Both lanes use the
8 MiB per-receipt bound. Shadow payloads also use the independent optional
observation allowance and yield to protected checkpoints and ready pilot
receipts. Existing combined receipts retain their original IDs and remain
readable. A separately sampled follow-up is outside the decision.

The scheduled replay commits the original run before admitting the optional
shadow attachment. Dated run and campaign trade exports link to a separate
per-game shadow export. An oversized or deferred attachment leaves the
original report and its export available. The Win $25 calculation uses the
official ask, exact reference and applicable fees.

The post-commit SQL observation binds the exact checkpoint, game, schedule,
target and accepted SGO receipt. An observation by T−9 proves the checkpoint
committed by its deadline. The export labels late and missing observations.
A newly recorded witness can produce another replay revision. Earlier exports
retain their pinned proof status. Later revisions read the immutable witness
after acquisition retention removes the original lookup rows. Campaign creation
and policy cutover remain separate owner decisions.

## Release verification

Migration 130 adds the protected shadow receipt table. Migration 131 adds the
exact checkpoint witness and per-run shadow attachment. Install both through
the guarded schema-maintenance release, including its pre-migration backup.

Use `tests/test_native_trading.py` for native-only discovery, exact reference
pairs, both-role matching, schedule skew, price audit and shared book reads.
`tests/test_native_observation.py` exercises failed, repeated and out-of-order
updates. Use disposable PostgreSQL for `tests/test_native_trading_sql.py` and
the protected capture and replay checks. For a Dashboard continuity release,
join ordinary scheduled source receipts, committed evidence and the signed-in
board. Capture a sportsbook line through successive observations and a native
book through a quiet interval and a material change. Record missing installed
evidence and the corresponding deterministic coverage. Protected T−10 receipts,
T−9 commit witnesses and saved replay have their own verification paths.
