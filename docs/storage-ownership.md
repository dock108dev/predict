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
| Live Dashboard | The collector updates `native_trading_offer` and its compact book summary and exact snapshot in one transaction. Readers use committed default-stake valuations, check exact validity and apply view filters and ordering. | Dashboard, Follow, and the official experiment's market catalog. |
| Personal decisions and quote history | The separate private SQLite journal owns original decision snapshots, append-only corrections and observed closes. Source PostgreSQL remains read-only to the journal sampler. | [My Bets, opportunity logging, consistent exports and backup](bet-journal.md). |
| Owner appearance | The separate private preferences SQLite file owns the applied palette, colors and appearance. Browser state is a cache; an uncommitted first save is not an applied preference. | [Appearance persistence and recovery](ui-design.md#composition-and-responsive-behavior), private `/api/appearance`. |
| Operations and policy evidence | `data_runtime` and `data_runtime_command` own Stop, pauses, heartbeat, and control acknowledgments. `current_row_state` holds reset epoch, committed source status, and refresh ordering. `delivery_clock` holds delivery telemetry. `public_fee_schedule` holds reviewed fee evidence and `schema_migration` records the upgrade history. | Admin, runtime authority, delivery diagnostics, and calculation. |
| First paper decisions | `paper_first_decision` owns one immutable first outcome per campaign, game, schedule and checkpoint target. Protected capture commits the evidence before the dispatcher evaluates it. | The live First paper decisions panel and its evidence exports. |
| Paper replay and grades | Campaign daily replay saves frozen run snapshots. Sporting results and the grading queue preserve versioned results on their own cadence. | Experiments trade and day ledgers, History & evidence, and exports. |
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

The four native Dashboard relations have a 512 MiB physical allowance for
the heap, indexes and TOAST. The existing shared SQL allowance is measured
with those relations excluded. T−10 reservations and retained research are
charged to the shared allowance, while native publication takes only its
publication lock and checks the Dashboard allowance. The process still
checks the combined physical limit and the host's free disk floor. Working
snapshot expiry and protected evidence retention have their existing owners.
Live book refreshes and prepared board reads continue during T−10. Bulk
venue discovery still yields to the capture window, and both paths retain
their existing venue transport budgets.

The first Dashboard page starts with a prepared snapshot. Focused reads
then return current ranked candidates from the same work tables, alongside
exact updates for displayed offers. Newly qualified offers can enter the
ranking immediately. The browser merges these committed results and orders
the visible rows by EV.

An admitted native offer links to the book revision whose source and receipt
clocks, confirmation, units, and exact same-outcome ask match the observation.
For a complemented price the link also identifies the original bid ladder.
Migration 091 binds any uniquely matching retained revision to its exact offer.
Later updates to the current book head do not change the price or evidence of
an older offer. An observation without a unique match keeps its own price and
source clocks and supplies no book depth to readers.

The ordinary app answers the superseded board endpoints with HTTP 410 and
points to `/api/comparison-current`. `/api/boards/readiness`, `/api/coverage` and
`/api/scanner` are still served. The historical `latest_board` tables are
available in Admin under `retained`. The data runtime starts `PregameOwner` for current pregame recovery; that owner
also starts `OrdinaryOwner` for independent research publication. Migration 082
owns the historical table transition.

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
