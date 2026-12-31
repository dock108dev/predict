# Storage ownership

The data process owns collection, current observations and affected-game calculations. The app
reads committed revisions. The Database tab defaults to `public`, which holds
the working schema. Select `retained` for historical research and retired
board records. Historical tools opt in with `open_retained()`. Migration 082
moved those relations and their foreign keys in place.

`current_rows.event_id()` and `current_rows.contract_id()` define the persisted
keys used by admission, current offer updates, and exact comparison witnesses.
The publication writes member event keys with that same event identity for
Coverage and Raw Odds to resolve. The worker capture and native desk use
`current_rows.project_quote()` to restore the SQL-owned source and receipt
clocks. The committed `data_runtime.config` selects
the active aggregate provider for working reads. `current_policy` supplies the
default for older configurations that omit that setting. Captured evidence
retains its own provider provenance.

| Facts | Authoritative storage and owner | Readers |
| --- | --- | --- |
| Source receipts | `acquisition_receipt` holds native queries, pages, rejected frames, and The Odds API featured, alternate, and census responses. `current_acquisition_image_parts` holds native stream images with their own synchronization and disposition. | Restart, acquisition diagnostics, alternate scheduling, and Raw Odds. |
| Native metadata | `current_native_market_body` holds each exact market body once. `current_acquisition_market`, `current_native_market_recovery`, and `current_native_catalog_recovery` carry census and recovery membership, clocks, and scope. | Native restart, census, and raw inspection. |
| SportsGameOdds evidence | `sgo_quote_revision` owns exact source quotes. `sgo_event_evidence` holds frame membership, separately timed venue catalog facts, and history counters. `current_sgo_history` retains bounded superseded observations. | Ordinary calculation, Quote Quality, and sportsbook display. |
| Normalized market data | `current_event`, `current_contract_storage`, and `current_offer_storage` own admitted identities and offer authority. Native offers point to `native_book_revision`, whose exact ladders live in `native_ladder_revision`. Independent depth belongs to its contract. | The ordinary comparison worker, Scanner readiness, and source diagnostics. |
| Calculation settings, inputs, and results | `comparison_policy_revision` has one active settings revision. `comparison_snapshot` and `comparison_snapshot_result` preserve original inputs and exact result bytes. New results also bind the settings revision with a foreign key. Ordinary results hold EV values and the default $100 modeled arbitrage payoff, with its fee evidence identity. | Live and manual comparisons, replay, and pinned Details. |
| Display and inspection | `comparison_publication` holds live and manual heads, current components, Coverage, and Scanner. `comparison_result_reference` holds ordered members, review pins, and leases. The compact read projection is on the exact result row. | Historical/research comparisons, modeled Arbitrage, Coverage, Raw Odds, and Scanner. |
| Current Opportunities | `current_pregame_calculation` holds complete per-offer values. `current_pregame_work` retains accepted affected-event work, and `current_pregame_revision` supplies a cheap read cursor. | Opportunities, Browse, Open Game, comparison and Trading Fees examples. |
| Current market offers | The collector updates `native_trading_offer`, `native_trading_book_summary`, and the exact `native_trading_snapshot` in one transaction. The shared reader binds the published quote, exact revision, valuation basis, book and reference status at one database read time. | Markets, offer details, Data Upcoming and game detail, and the live T−10 paper worker. |
| Saved market captures | `market_pull` and `market_pull_scope` retain captured offers and inputs. `sgo_last_seen` preserves the last accepted observation for history. | Market history, First seen, Last seen, T−10 captures, and exact evidence. |
| Exact saved market bodies | `market_pull_evidence` stores the recent immutable body. `market_evidence_archive` resolves the same pull ID and body digest after verified reclaim. Scope rows, attempts, receipt membership and audit links remain in SQL. | Saved market detail, quote evidence, arbitrage replay and exact market export. |
| Personal decisions and quote history | The separate private SQLite journal owns original decision snapshots, append-only corrections and observed closes. Source PostgreSQL remains read-only to the journal sampler. | [My Bets, opportunity logging, consistent exports and backup](bet-journal.md). |
| Owner appearance | The separate private preferences SQLite file owns the applied palette, colors and appearance. Browser state is a cache; an uncommitted first save is not an applied preference. | [Appearance persistence and recovery](ui-design.md#composition-and-responsive-behavior), private `/api/appearance`. |
| Operations and policy evidence | `data_runtime` and `data_runtime_command` own Stop, pauses, heartbeat, and control acknowledgments. `current_row_state` holds reset epoch, committed source status, and refresh ordering. `delivery_clock` holds delivery telemetry. `public_fee_schedule` holds reviewed fee evidence and `schema_migration` records the upgrade history. | Admin, runtime authority, delivery diagnostics, and calculation. |
| First paper decisions | `paper_first_decision` owns one immutable first outcome per campaign, game, schedule and T−10 target. `native_trading_paper` screens the committed Dashboard evidence and hydrates the qualifying revisions. A present reference with a missing or invalid probability is evidence failure when no valid ticket qualifies. The grading link uses the retained game identity and result. | The live First paper decisions panel and its evidence exports. |
| Paper grades and saved reports | The live paper grader joins retained sporting results to frozen Dashboard tickets. Historical reports retain their saved inputs and results for inspection. Historical replay belongs to offline tools. | Paper Trading → Trades, Admin → Support and saved exports. |
| Odds history | The opt-in collector stages admitted pregame material changes and their source witnesses in `odds_archive_*`. An independent worker verifies immutable off-host shards before acknowledging their staged membership. In-game quotes are working data, with exact evidence retained for saved or pinned inspections. | [Archive verification and replay](odds-archive-operations.md). |

## Remaining working relations

The working schema before migration 092 has 25 top-level tables, including the
migration ledger. Migration 092 adds five bounded archive tables.
`retained` has 45 top-level historical tables. The Database tab can include
SQL read views, partitions, and sequences on demand. The views expose the
existing query shapes without additional stored copies.

Provider accounting lives separately in the collector's guarded ledger and
quota files, including SportsGameOdds reservations and unresolved charges.
The collector owns writes to saved state and protected staging. The web role
reads retained evidence through a read-only mount and submits supported controls
through PostgreSQL. Historical review pins and leases protect their exact inputs.
The working database uses compact calculation packets and versioned display
fragments. Filters sort eligible values from the publication. A custom arbitrage
stake uses the same payoff function at the requested amount. Native and
aggregate landing keep distinct receipt formats. Scanner retains its own
observed-depth sizing and ticket policy.

The native Dashboard relations have a 512 MiB physical allowance for
the heap, indexes and TOAST. The existing shared SQL allowance is measured
with those relations excluded. T−10 reservations and retained research are
charged to the shared allowance, while native publication takes only its
publication lock and checks the Dashboard allowance. The process still
checks the combined physical limit and the host's free disk floor. Working
snapshot expiry and protected evidence retention have their existing owners.
Venue discovery, book refresh and both board publishers continue throughout
pregame. The ordinary and study workers share the same paced venue clients.
An optional study trail write that encounters a lock can leave an audit gap
without rolling back the working price.

An early SportsGameOdds checkpoint claim checks capacity for the required
paired T−10 reservation before dispatch. If a valid paid pregame page arrives,
the checkpoint worker passes that same receipt to working ingress before the
research save. Working admission and the accepted receipt index commit
together. The research save keeps its own disposition, so Data can show the
accepted response even when the research capture is refused or the original
bytes are unavailable. The handoff preserves the original pull and attempt,
uses the existing storage and source controls, and makes no second request.

Ordinary SportsGameOdds admission commits current facts together with the
physical attempt, receipt digest, receipt clock and returned-event membership
in `market_pull_receipt`. An accepted empty page writes the receipt without
adding working facts. Exact refreshes settle their pull in the same
transaction. Discovery retains the accepted page and its cursor hash while
the traversal owner still decides the final pull status.

### SportsGameOdds receipt audit

| Lane | Physical receipt and parse | Admission, matching, and downstream use | Original and accounting |
| --- | --- | --- | --- |
| Monitor, ordinary event refresh, discovery | The guarded SQLite request trace records the physical attempt, allowed request scope, HTTP response, and typed parser result. A main-only fallback has its own attempt with the malformed alternate attempt as its parent. A discovery traversal can own several attempts through its accepted cursor chain. | PostgreSQL `market_pull_receipt` owns accepted membership. The working transaction records event and reference dispositions in `receipt_audit_item`. The offer snapshot retains the exact reference inputs and their own receipt times, while `receipt_audit_use` indexes the resulting offer revision. | The ordinary manifest owns the original body and its own availability. SQLite reservation, breakdown, and settlement continue to own provider charges. |
| Paid early and protected checkpoint acquisition | The same guarded request trace records one physical attempt even when a batch projects onto several logical checkpoint pulls. The trace holds those logical member IDs independently of the attempt. | A paid early response can enter the same working ingress before research admission. The logical `market_pull` and accepted membership carry each member's research disposition separately. Paper only gains an exact-consumption link when the frozen trail names the offer revision. | The original manifest belongs to the ordinary or protected T−10 archive according to the capture lane. Ledger settlement survives both original retention and research refusals. |

The collector funds one in-flight ordinary page under the shared writer lock,
database cap and filesystem floor. Ordinary admission and receipt recovery
do not acquire the experiment lock or consult the study schedule. Study
admission accounts for one ordinary page alongside near-term packet estimates,
claim metadata and existing holds. A constrained database can admit a working
page while the study records a capacity gap. Optional
research publication and odds archive staging leave runway for the
scheduled capture forecast and the ordinary page. Archive staging reports
coverage gaps when it exhausts its queue or has insufficient capacity.
The original-response stores maintain independent hot allowances and follow
their verified archive index after moving a body to durable storage.

Checkpoint DAGs, saved decisions, grades, campaign versions, paper-report
dependencies, and exact pull and attempt manifests remain owned by their
existing online tables. The normalized body export does not substitute
for those owners or the original-response archive. [Reclaim and recovery](odds-archive-operations.md#verified-market-and-original-evidence)

A receipt ID uses the guarded attempt key. A digest identifies body content
and can be shared by multiple attempts. A whole-body JSON failure records
its known transport and parser facts without an accepted membership row.
Valid empty responses record zero returned events and accepted membership.
For an identifiable failed event, the parser records its structural position
without exposing provider text. SportsGameOdds counts provider events; their
working reference and offer links may have different outcomes within the
same event. An oversized link list carries a count of omitted destinations.
The item index and exact publication links expire under the shared receipt
audit window and may be refused at its capacity boundary. Retained source
records still provide their own clocks and exact joins where available.

### Optional exchange receipt windows

The receipt audit shares a 192 MiB physical limit across receipts, items and
publication links, including indexes. This accommodates concurrent subscriptions
and 100-market batches within the existing database allocation. New Kalshi HTTP batches rotate after
20 minutes because each batch fans out to many market items. New Polymarket
US HTTP polls rotate after 90 minutes, allowing an hour of comparisons.
The stored `book_expires_at` governs both a receipt and its items. HTTP
records written before migration 168 retain their original six-hour window.
Stream receipts rotate after ten minutes and publication links after fifteen.
Other compact evidence keeps its six-hour window. All are upper bounds on
coverage. Capacity refusals are counted separately and never renew a price.
The report exposes `book_evidence_minutes` by source and lane. The audit
does not control working snapshots, paper attempts, grades or provider charges.

When a fee or settlement review invalidates a current calculation, the
collector keeps the original in conditional history before publishing the
refusal. These records count against the observation allowance and the
physical SQL and disk limits. Checkpoint reservations apply to the shared
research allocation, and conditional history is accounted for in
`conditional_calculation_bytes`.

Dashboard initial load, refresh and notification-driven updates read the
same working offers as quote details and Data Upcoming. Notifications signal a
committed change. Each read applies its own grouping and filters over the
published values. Markets and offer details preserve the exact selection during
updates. Data Upcoming sorts by next start and groups the best eligible main
line per family. It labels a sportsbook-only reference when a family has
no eligible venue line. These reads use PostgreSQL without provider requests
or scheduling recalculation.

An admitted native offer links to the book revision whose source and receipt
clocks, confirmation, units, and exact same-outcome ask match the observation.
For a complemented price the link also identifies the original bid ladder.
Migration 091 binds any uniquely matching retained revision to its exact offer.
Later updates to the current book head do not change the price or evidence of
an older offer. An observation without a unique match keeps its own price and
source clocks and supplies no book depth to readers.

The installed app returns HTTP 410 for the retired Scanner page. Its APIs
and frontend assets are checkout-only. Data uses the retained
`/api/odds-replay` read for saved captures. The collector starts `PregameOwner`
for current pregame recovery. The T−10 worker can record a decision from
committed working offers when the independent Data capture could not register
or complete. Historical `latest_board` records remain retained.
[Scanner fixture](../offline/scanner/README.md)

For an installed upgrade, quiesce the app and data processes and create a
private custom-format PostgreSQL dump with `pg_dump -Fc`. Capture exports
cover historical captures only. Keep the provider accounting files with the
upgrade evidence. The migration owner verifies the exact applied filename
and checksum prefix before running pending scripts in one transaction.
If it reports an unfamiliar version or changed checksum, check the source
version and database target before retrying.

Use the [off-host restore workflow](odds-archive-operations.md#off-host-restore)
to verify a checksum and load an empty PostgreSQL 16 cluster. Verify the
migration ledger, saved run hashes, and durable Stop and pause state. Compare
the restored source work with the preserved collector spool, originals, quota
and account records. Keep later records available during rollback and reconcile
any request with uncertain charge or completion before resuming dispatch.

Native metadata conversion proceeds in bounded maintenance turns. Legacy inline
rows remain readable while they convert. Existing capacity limits still apply.
The number of inline rows remaining can be checked with `metadata_id IS NULL`
in `current_acquisition_market` and `current_native_market_recovery`.

### Native Dashboard books

| Lane | Receipt and validation owner | Working and historical evidence |
| --- | --- | --- |
| Novig HTTP book | The public book client issues one physical ID at dispatch. The Dashboard validates the exact market, source clock and depth. | The receipt audit retains safe transport and validation facts. The native writer records accepted, unchanged, rejected or withdrawn outcomes and exact snapshot use. |
| Kalshi HTTP book batch | The shared HTTP client gives the response one physical ID. The validator distinguishes returned tickers from missing requests and duplicate returned entries. | Receipt counts use physical returned entries. The book and exact offer snapshot retain the consumed input and its original time. |
| Polymarket US stream and HTTP fallback | The Dashboard stream owns image arrival, subscription and connection context, and continuity. The HTTP fallback issues its own physical ID. | The existing writer selects eligible stream or HTTP evidence. Exact offer snapshots retain which proof they used. Stream item identity uses the image's slug and keeps the resolved market ID separately. |

Native raw provider bodies have no ordinary archive. The bounded audit
stores metadata only. History predating the audit can supply immutable
offer, book and reference revisions with their actual clocks, with a gap
where retained data lacks a physical receipt identity. The installed
Dashboard book workers have their own venue acquisition policy and run
independently of the general direct-source configuration flags.
