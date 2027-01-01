# Architecture and data

The data process owns source collection, admission and affected-game calculations.
The web process serves Markets, Games, Paper Trading and Admin from committed PostgreSQL
records and local owner settings. Archive export and paper grading consume admitted
observations through their own workflows. Scanner previews run in checkout fixtures.
[Current pregame](current-pregame.md) · [Runtime](data-app-runtime-contract.md)

## Personal workspace

- **Markets** (the Dashboard at `/`) shows committed native venue offers. Exact game and role
  matching tie eligible offers to current sportsbook references. The board and
  open quote keep the last accepted market state through routine refreshes.
  Authoritative changes and kickoff govern eligibility. A known continuity loss
  preserves observed odds and EV and requires an execution recheck. Publication
  notices refresh the committed board.
- **Paper Trading** (`/paper-trading`) reads offers, decisions, simulated
  trades and results across eligible periods. Dates and filters affect the
  report only. Enable, Stop and prospective rule changes check current owner
  state. Older policies retain their own decisions and financial evidence.
- **Games** (`/games`) groups saved markets by game, market family and period
  before pagination. Exact `/data` bookmarks retain their evidence context.
  The offer inspector opens exact revisions, source receipts, historical pulls
  and saved evidence. A newer covering attempt can withhold a numeric headline
  while the previous complete capture remains in History.
- **Admin** (`/admin`) opens Administration. Use Collection controls, Paper Trading
  controls or Investigation tools for diagnostics, Quote trace and Database.
  Stop, Resume, source pauses and fee edits use protected commands.

The browser reads stored data during ordinary navigation, refresh and inspection.
Saved comparisons preserve their original capture, fee assumptions and revision.
Opportunities bookmarks open Dashboard. Browse, game and replay bookmarks open Data.
Legacy `/settings` opens `/admin?section=operations`. Generic `/research` and
`/experiments` entries open Paper Trading. **Admin → Support** resolves exact
paper evidence. A research ID and revision open Data checkpoints. The
[router](../app/dashboard/workspace_routes.py) rejects obsolete launch links.
[Workspace guide](personal-data-workspace.md) · [Paper Trading](paper-trading.md) · [Earlier policies](paper-experiments.md)

## Product boundary

Predict presents observed prices and modeled opportunities. Data keeps source
observations available when a reference or fee input is missing. Calculations
depend on documented fee assumptions, and price comparisons use illustrative
allocations. The journal retains manually reported fills and exposure. Exchange
orders, executable depth and slippage are outside those records.

## Ordinary current data flow

The data and web processes share PostgreSQL. Existing adapters admit ordered
observations with original clocks. The source transaction commits offers and
their receipt before publishing the Monitor projection. If projection fails,
the committed receipt still describes accepted source evidence. The collector
resumes the queued local projection from retained inputs after a retry or restart.
The app reads, groups and pages indexed SQL records. Kickoff, sporting status,
explicit withdrawals and scoped line omissions govern pregame removal.

`DatabaseIngressSink` commits directly through `CurrentRowStore`; ordinary
collection does not construct a journal or import old diagnostics. Migrations
013–015 add bounded runtime controls and latest results to the current-row schema.
Protected accounts, quota, reservations, settings and financial records retain
their separate owners. No sports reset is part of separation.

SportsGameOdds commits its affected offers through the native trading publication
path. The Odds API provider value still identifies historical data and its saved
Novig pause. The installed runtime reads that provider's sealed accounting history
without inspecting credential files. Historical response parsers preserve the
source event identity, original prices, clocks and receipt digests.
[Retained provider fixtures](../offline/odds_api/README.md)

The data CLI selects `CurrentService(database_mode=True)`. The app CLI selects
`RuntimeClient` and current SQL readers. `DatabasePipeline` owns startup, expiry
and Stop. Stop revokes dispatch and reports incomplete cleanup until owned workers
and clients close and ownership is released. The data runtime calls shared
financial owners. Explicit selected Details and ticket calculations retain bounded
transient sizing.

### Following an offer through Markets

The writer stores an exact revision and its default calculation. A read
selects committed heads first and hydrates selected snapshots in batches.
To tighten the minimum-size rule, change `supports_stake` in
[eligibility](../app/storage/native_trading_eligibility.py). The default
calculation, retained and live depth, pin explanation and page coverage use
that predicate. Stake selection and legacy revaluation remain explicit at
the call sites. The focused SQL prefilter in `_current_market_heads` must
admit every possible candidate. Check that bound as well when relaxing
a rule. Browser code consumes the resulting evidence. Register new browser
imports in `workspace_app.WORKSPACE_ASSETS` so the installed server can
serve them from the wheel.

#### Kalshi and Polymarket US valuation and availability

[Net-win pricing](../app/comparison/net_win.py) sizes the posted ask independently
of displayed depth. Each valid level contributes a purchase and a fee to
the actual modeled cash commitment. Win profit is settlement proceeds less
that commitment and any settlement fee. Net EV divides the probability-weighted
net cashflows by the commitment. Use the conservative exact paired SGO reference.
Without a supported equality outcome, fee policy or reference, keep the affected
measure unknown. A custom preview never replaces the recorded model.

Active Kalshi markets support hundredths of a contract even after the old
fractional flag disappeared. See the April 17 [API change](https://docs.kalshi.com/changelog.md).
An aggregated level cannot disclose individual fills. Bound direct-member
[fee rounding](https://docs.kalshi.com/getting_started/fee_rounding) using
the smallest possible fragments, including the order rounding accumulator.
Polymarket US uses the [standard retail taker cap](https://docs.polymarket.us/fees).
Actual fills, account rebates and realized returns are outside the model.

The [study ledger](../app/storage/availability.py) starts empty. Start and Stop
serialize with ordinary publication. Each material change freezes a new row
with pending work inside the same transaction. The native writer keeps each
accepted selection in order, before the grouped notice. SGO admission also
evaluates affected working offers before the deferred reference queue can
replace a generation. Immutable observations outlive the Dashboard cache.
A failed capture leaves a coverage gap. Reconciliation can recover surviving
heads as interrupted and cannot recreate lost intermediate books.

The [collector](../app/collection/availability_worker.py) issues new GETs after
commit using the shared venue transport, concurrency, budget and throttle
state. Each venue has one serial study reader. It reserves the other pool
slots’ share of the hourly request and byte limits for the remaining time
in the hour. Ordinary collection can use the entire allowance. An exhausted
study allowance produces an inconclusive result.

The collector's [Polymarket US scheduler](../app/collection/pmus_dispatch.py)
shares one start clock across Dashboard catalog, identity, fallback book,
checkpoint and study GETs. It spaces physical starts by at least 120 ms,
allows three in 1.01 seconds and smooths sustained demand to 10,000 an hour.
These are local controls. A server can still return HTTP 429. Ordinary fallback
books and study reads each retain a separate half-second interval. One
ordinary caller at a time queues for the next start alongside the study.
Network responses can overlap. A slow study control check yields its turn
and must recheck permission if another request intervenes.

A 429 pauses both consumers for the longer of the exchange wait and local
backoff. The collector keeps the controlling receipt ID, consumer, endpoint,
timestamps and expiry in its state directory in `pmus-cooldown.json`.
After expiry, recovery depends on which requests were refused.

- For book refusals alone, all readers share five book starts per rolling
  10.1 seconds, spaced by at least 1.01 seconds. Another refusal reduces
  that allowance to four. Listings use the ordinary shared clock.
- A listing refusal applies the shared recovery gap of 510 ms, rising to
  1,010 ms after another distinct pause. A shorter overlapping refusal
  still counts as evidence of listing pressure. The longest pause retains
  its original receipt. A book refusal at the maximum shared gap adds the
  five-book limit while that gap remains active.
- After each ten quiet minutes following expiry, recovery relaxes by one
  level. Two quiet intervals clear the shared pressure history. These
  settings are local policy. The mandatory pause and recovery mode survive
  restart. The rolling start history belongs to the running collector.

A study committed during an existing pause can wait for expiry before its
first request if at least three seconds would remain before the result or
market deadline, whichever comes first. That reserves half the window
plus the minimum interval between requests. Already refused requests and
peers committed before the refusal do not retry.
The first start must leave room for the mandatory half-second spacing
before the listing. If even that minimum cannot fit, the check records
the missed cutoff without spending a book request. The five-second
deadline still applies to the completed verification.
Book waits leave the shared start lock, transport and budget available.
The collector checks admission again at dispatch. A changed pause receipt
invalidates a pending turn even if its pause has already ended.

The Dashboard keeps its expiry renewal first, then rotates the other
selected fallback markets together with their opposing sides. A local
deferral leaves a market due. During fallback waits, the same publisher
checks for new stream images every half second and acknowledges a batch
only after a successful save.

The last scheduling decision's shared gap and book allowance are visible
under `dashboard_depth.pmus_requests` as `min_gap_ms` and `book_window_limit`
(zero means no additional book limit). `book_window_deferred` counts reads
that could not fit the book wait. `availability_pause_waits` counts waits
before a study's first request.
An unreadable record blocks these Polymarket GETs and reports
`cooldown_unavailable`. The collector reports physical starts and refusals
by consumer and endpoint in `dashboard_depth.pmus_requests`. These counters
restart with the collector. A study refusal stays inconclusive. It never
triggers an automatic retry of that observation.

A burst of Polymarket US changes for the same selection can share the raw
responses when all were already committed and claimed before the request.
Each one checks its own source clock, contract, price limit and current
reference. Later arrivals get a new request. The worker never publishes its
reads back to the board. The durable queue
works across missed notifications. A claimed read interrupted by a crash
expires visibly. No retry replaces it. Timing begins at a deferred SQL
trigger in the commit phase, which includes any remaining commit delay.
The dispatch target is one second at p95. Results after five seconds are
late, with separate price, size and edge evidence. Neither setting expires
a Dashboard quote. Verify exchange movement at the original probability
and compare with a fresh read of already-admitted SGO inputs.

The [report](../app/research/availability_report.py) reads only the selected
run. See [owner workflow](personal-data-workspace.md#paper-trading).
The web role changes study controls and resolves pending work on Stop.
The collector records observations and verification. Migration 165
invalidates only the two venues’ mutable heads until a new receipt arrives.
Deploy through [schema maintenance](hetzner.md#releases) and keep the backup.
Earlier images cannot validate the newer migration ledger. Protect subsequent
accounting and evidence before considering a restored database.

#### Novig comparison and execution

Markets answers what the venue last offered and what that exact ask costs
at the selected purchase budget. Use one committed revision for the venue,
depth, fee policy and matched sportsbook inputs. Read those facts even with
zero experiments. Acquisition and publication use ordinary demand and source
ordering. A T−10 task, Paper decision or optional audit cannot reserve a
place in the ordinary queue, set its deadline or veto a market commit.

An acknowledged Kalshi or Polymarket US pause also invalidates earlier HTTP
receipts for that venue. Repricing a saved book against updated sportsbook
odds does not confirm the exchange price. The most recent acknowledged pause
per venue remains inside the existing 64-command history. Games excludes
explicitly paused exchange names from SGO preview and detail comparisons.
Normal sportsbook inputs remain available.

| Evidence or change | Ordinary comparison | Execution and history |
| --- | --- | --- |
| Active pregame ask | Show observed price, age and quantity. Model only the supported amount at that price. | Assess the original receipt and exact revision independently. |
| HTTP cache or action window ends | Keep the price, supported fee, valid EV and order. Show “Recheck before execution.” | Reject at the exclusive deadline, including during a delayed publication, 304 or restart. |
| New book or size | Recompute using that image, purchase budget and applicable fees. A thin ask shows the actual size. | Require actual evidence for the requested size. A win target is a separate calculation. |
| Exact sportsbook change | Revalue the affected offer and update the full order without moving its observation time. | Neither the receipt nor the action deadline advances. |
| Missing, pending, changed, withdrawn, interrupted or expired reference | Preserve venue economics. Withhold current fair odds and EV until the exact paired witnesses qualify. | Keep any previous calculation dated and attached to its original inputs. |
| Empty, suspended, withdrawn, rescheduled or closed market | Honor the specific reason. Clear unsupported comparisons and end pregame at the earliest applicable close. | Refuse the action. Retain historical values only with their own identity. |
| Collector interruption, Stop or pause | Withhold current authority. An unrelated runtime cannot establish venue health. | Persist the interruption through recovery. Require a newer receipt and confirmation for each affected offer. |

The public REST adapter records source time when supplied, local receipt,
HTTP origin evidence and sequence. Its cache-adjusted five-second ceiling
can leave one second or less after receipt. Keep that ceiling in
[execution authority](../app/storage/native_trading_quote.py). A repeated
cached response, heartbeat, read, rescore or repaint cannot renew it.
Prolonged silence during healthy rotation leaves a dated observation whose
liquidity may have changed. A delayed poll proves neither an empty book nor
an unchanged fill. A stalled or failed Novig feed or the loss of its owning
runtime heartbeat is independent evidence of interruption. Check the
[runtime watermark](../app/collection/runtime_status.py) on direct reads and
when serving an existing worktable. A cold saved page cannot prove membership.

[Valuation](../app/storage/native_trading_values.py) owns the posted-level
fee, payout and net EV. Preserve fee exclusions and unsupported terms.
Use the selected budget in Markets, the inspector and Verify. Never borrow
the discovery fill, a neighboring line or a different saved ask. Inspect
the original export separately from the latest preview. Preserve frozen
decisions, grades and the stricter checks before Paper dispatch.

[Direct and focused reads](../app/storage/native_trading_dashboard.py),
[prepared pages](../app/dashboard/dashboard_snapshot.py) and the
[open browser](../app/dashboard/opportunity_static/current/dashboard-eligibility.js)
apply comparison and action limits separately. Reconcile replacements by
identity. Filter and group the complete population, order alternatives and
groups by exact EV or displayed observation clock, then paginate. Resolve
ties deterministically. A new receipt may move an unchanged book in age
order. Use the separate state-change clock to avoid a false New +EV alert.
Keep confirmed market counts separate from comparable sides and grouped bets.
See the [regression checks](development.md#markets-delivery-under-concurrent-writes).

## HTTP surfaces

| Installed surface | Responsibility |
| --- | --- |
| `/`, `/paper-trading` | Markets and the continuous Paper Trading workspace |
| `GET /api/paper-trading/history` | Date-scoped history, filters and matching CSV downloads |
| `GET` and `POST /api/paper-trading/state` | Current operating state and protected owner actions |
| `/admin?section=support`, `GET /api/paper-trading/support` | Diagnostics and exact retained evidence |
| `/games`, `/data` | Saved markets, exact offers, original receipts and retained evidence |
| `/admin` | Administration overview and investigation tools |
| `/admin?section=operations` | Collection, Novig Paper controls, sources, usage, holds and storage |
| `/admin?section=calculations` | Fee assumptions |
| `/api/research/dashboard`, `/api/research/dashboard-updates`, `/api/research/dashboard-liquidity` | Committed Dashboard reads, Novig publication notices and scoped amount evaluation |
| `/api/research/workspace/availability` and retained campaign and report readers | Exact historical observations, policy-specific exports and saved results |
| `/api/research/data-upcoming`, `/api/research/games`, `/api/research/game`, `/api/research/markets`, `/api/research/market` | Current main lines, grouped Data reads and selected acquisition evidence |
| `/api/raw/prices`, `/api/raw/inputs` | Retained raw price and source evidence reads |
| `/api/odds-replay`, `/api/workspace/session` | Saved captures and retained sessions with revision-bound details |
| `GET /api/health`, `GET /api/workspace/status`, `GET /api/workspace/collection` | Health, operating status and compact collection state |
| `GET /api/admin/status`, `GET /api/admin/current`, `GET /api/admin/activity-mode` | Operating detail and compatibility status reads |
| `POST /api/admin/current`, `PATCH /api/workspace/fees` | Protected collection commands and fee settings |
| `GET /api/comparison-snapshot`, `GET /api/comparison-snapshot/details` | Read a retained comparison and its exact captured inputs |
| `/api/workspace/mens-d1` and its evidence routes | Dated schedule, capture and result coverage |
| `/admin?section=t-10` | T−10 trail |
| `/admin?section=data-flow`, `GET /api/admin/data-flow` | Read-only owner audit of incoming receipts, processing dispositions and exact offer revisions |
| `/ev`, `/browse-odds`, `/game`, `/odds`, `/raw-odds`, `/replay`, `/research`, `/settings`, `/coverage` | Compatibility bookmarks. Their context determines the [workspace destination](personal-data-workspace.md#bookmarks-and-preserved-capabilities). |
| `/arbs`, `/scanner`, `/my-bets`, `/about`, `/trading-fees` | HTTP 410 retirement pages with links to current workspace destinations |

In the installed app, `/api/pregame` and `/api/comparison-current` return
HTTP 404. The retired `/api/current` interface, including
`/api/current/prices`, returns HTTP 410. The
[workspace app factory](../app/dashboard/workspace_app.py) owns the mounted
surface. The [board contract](comparison-board-api-contract.md) and
[current-state contract](contracts/predict-current-1.md) document separate
retained and injected readers. Shared Host/Origin and request validation apply.

## Identity and calculation

The [reference contract](reference-contracts.md) defines source lineage, quote
clocks and eligibility for fair-price inputs.

Occurrence resolution groups sporting events using exact metadata and bounded
matching provenance. Display grouping does not merge native economic contracts:
NO, Short, tie treatment, completion windows and quantity units remain distinct.
Conflict or ambiguity cannot authorize a cross-venue hedge.

Shared versioned fee/payout/reference definitions are referenced by current
offers and transient calculation inputs. Selected Details expands its coherent input context, using an expected-revision
check or its bounded captured selection frame. A leased selection retains its
original facts across live updates and becomes captured when dependencies change;
that cache lease never renews price freshness or current financial eligibility.
A context binds game, instrument/pair, relevant input revisions, policy and engine;
it does not require a permanent sports snapshot/result. Changed/reset/removed
inputs are explicit rather than new clocks beside old money. Defaults and HTTP overrides use one policy owner. Financial and display benchmark
consumers use the same validated original outcomes and no-vig weights.
Single and opposing allocation evaluators reuse fee, payout and funding owners.
Conditional EV, complete modeled EV and scenario minima have separate meanings.
Requested-trade calculations can inspect retained prices when their models still
apply, while stale or stopped dependencies remove current positive eligibility.
`comparison/calculation_availability.py` distinguishes numeric current and
last-known results, missing references, unsupported inputs and calculation failures,
including per-metric and scoped summaries. Original clocks, the evaluation instant
and actual calculation completion stay separate. See the
[financial contract](requested-trade-financial-contract.md),
[availability transport](comparison-board-api-contract.md#calculation-availability)
and [combined inputs](combined-occurrence-input-contract.md).

## Storage and retained readers

`storage/store.py` provides project connections and ordered migrations. Current
working tables are independent of retained sports history.
`storage/current_reset.py` declares the exact legacy sports SQL/file allowlist,
refuses unexpected dependencies and verifies protected state. Startup
does not run this reset or import discarded sports data. Old codecs and archive
readers remain for separately selected research paths; ordinary routes do not
fall back to them. Account/configuration owners retain separate lifetimes.

Finite collectors use `CoverageOwner`, `ContinuousSession` and acknowledged
journals. Flat or segmented saved packages are verified before projection;
replay and successful finalization precede completion publication. Pending files
or journals alone do not establish completion. Research and result/reference
imports keep their original cutoffs and never become fresh observations.

Retained routes include `/api/status`, `/api/sessions`, `/api/dashboard`,
`/api/calculate`, `/api/resolution`, explicit `/api/start` and `/api/stop`, saved
history, reference/result imports and native-review/source-contract downloads.
They require their own configured session and do not inherit ordinary acquisition
permission from a read. Watchlists store filter criteria, not dispatch authority.
History workers are bounded local readers; request cancellation does not discard
an active worker's resource ownership.

## Module ownership

Paths are relative to `app/`.

| Domain | Authoritative modules |
| --- | --- |
| Entry points and workspace routes | `dashboard/opportunity_board.py`, `dashboard/workspace_app.py`, `dashboard/workspace_routes.py` |
| Paper Trading | `storage/paper_control.py`, `storage/paper_configuration.py`, `research/paper_history.py`, `dashboard/paper_support.py` |
| Historical reports and paper evidence | `dashboard/research_workspace_api.py`, `research/workspace.py`, `research/paper_campaigns.py`, `dashboard/paper_results_view.py` |
| Dashboard publication | `storage/native_trading.py` commits native observations, publishes changes and exposes the read entry points. `storage/native_trading_values.py` computes exact values for the committed basis and retained calculations. |
| Committed reads | `dashboard/research_api.py` owns the read-only repeatable-read transaction and SQL clock. `storage/native_trading_dashboard.py` selects heads, batches missing depth and display evidence, and assembles the response in that transaction. Data and research consume its current-offer reads. |
| Eligibility | `storage/native_trading_eligibility.py` classifies heads and applies the ordered price, execution, odds and size checks for both ranking and pin explanations. `storage/native_trading_quote.py` owns production quote authority and deadline reasons. |
| Display evidence | `storage/native_trading_projection.py` turns the supplied heads and hydrated views into display rows, saved evidence, tracked pins and arrivals. It performs no SQL. |
| Page publication | `dashboard/dashboard_snapshot.py` groups complete bets, filters and orders pages at read time. `dashboard/dashboard_worktable.py` owns refresh, overlay generations, cache validity and publication wakeups. |
| Live paper decision inputs | `storage/native_trading_paper.py` consumes committed heads and sizing evidence for `research/paper_board.py`. Markets runs independently of Paper Trading. Study checkpoint schedules never determine board eligibility or publication priority. |
| Dashboard browser selection | In `dashboard/opportunity_static/current/`, `dashboard-eligibility.js` projects a quote for the selected view and time, including exact pins, interruption and saved evidence. `dashboard-page.js` selects and orders visible quotes from the packet and a sampled clock and lane state. It computes the next display boundary. |
| Dashboard controller | `dashboard.js` owns request generations, subscriptions, timers, focus, pointer protection and DOM updates. `dashboard-committed.js` reconciles scoped packets by exact identity. `research-tools.js` refreshes open details and preserves original export evidence. |
| Data views and evidence | `dashboard/research_api.py`, `storage/market_board.py`, `storage/acquisition_snapshot.py`, `storage/research_catalog.py`, `dashboard/replay_api.py` |
| Background lifecycle/status/controls | `collection/data_runtime.py`, `collection/runtime_status.py`, `collection/runtime_client.py` |
| Configuration and lifecycle | `collection/current_policy.py`, `collection/current_service.py`, `collection/local_ownership.py`, `collection/current_native.py` |
| Sportsbook scheduling and accounting | `collection/sportsgameodds_schedule.py`, `collection/sportsgameodds_ledger.py`. Historical Odds API accounting reads use `collection/current_quota.py`. |
| Credentials and recovery | `collection/sportsgameodds_worker.py`, `collection/venue_access.py`, `collection/current_service.py` |
| Native HTTP transport | `collection/native_http_transport.py`; `collection/continuous_rest.py` owns sequential admission/pacing/retries with session-owned budgets and an explicit clock |
| Native discovery selection | `collection/current_native_catalog.py` owns pure bounded selection/diagnostics; `collection/current_native.py` owns discovery/stream lifecycle |
| Direct admitted-only current ingress and guards | `collection/current_database.py`, `collection/current_storage_policy.py` |
| Current pregame writes and committed-row reads | `storage/current_pregame.py` owns affected-game calculation/recovery and keeps the public `read` facade; `storage/current_pregame_read.py` owns pure SQL filtering, grouping and pagination. The facade supplies the clock and configured route resolver without changing transaction ownership. |
| Current SQL ownership and reset | `storage/current_rows.py`, migration 012, `storage/current_reset.py` |
| PostgreSQL authority | `storage/store.py` owns connections and migrations. `storage/database_roles.py` owns the managed grants for web, collector and archive operations. |
| Shared latest publications and readers | `storage/latest_board.py`; `storage/board_capture.py` owns bounded capture planning and `storage/board_view.py` owns pure captured-result rendering |
| Selected current inputs and transient calculations | `storage/comparison_board.py`, `dashboard/comparison_board_api.py`, `dashboard/comparison_slate.py` |
| Occurrence and native adaptation | `comparison/occurrence_matching.py`, `comparison/event_links.py`, `comparison/combined_inputs.py`, `comparison/combined_native.py`, `comparison/domain.py`, `comparison/source_inputs.py` |
| Policy and request overrides | `comparison/estimated_policy.py`, `comparison/effective_policy.py`, `dashboard/query_policy.py` |
| Named benchmark | `comparison/benchmark.py`; retained gross references use `collection/current_benchmark.py` |
| Financial assembly | `comparison/current_metrics.py`, `comparison/estimated_ev.py`, `comparison/estimated_pair.py`, `comparison/requested_sizing.py`, `comparison/estimated_consumer.py`, `comparison/financial_metrics.py` |
| Calculation availability | `comparison/calculation_availability.py`; board/slate presenters summarize evaluated results before filtering |
| Shared input graphs | `comparison/shared_templates.py`, `comparison/current_dependencies.py`, `comparison/projection_batches.py`, `comparison/current_details.py` |
| Current-state compatibility | `dashboard/current_state.py`, `dashboard/current_contract.py`, `dashboard/current_incremental.py` |
| Browser boundary and presentation | `dashboard/local_security.py`, `dashboard/request_guard.py`; authored current-board modules under `dashboard/opportunity_static/current/` |
| Retained lifecycle and projection | `dashboard/coverage_owner.py`, `dashboard/session_projection.py`, `dashboard/session_history.py`, `collection/continuous.py`, `collection/continuous_streams.py` |
| Shared domain mathematics | `fees/`, `settlement.py`, `normalization/`, `depth.py`, `opportunities/percentages.py` |

Native scoring applicability has one ordinary owner:
`comparison/native_scoring_scope.py` (`resolve`, `attach`, `source_rules` and
`publication_dependencies`). `combined_native` and `current_normalized` use it
for admission; observation publication and Coverage use its source/type dependency
keys. It verifies shared source evidence plus each observation's own identity,
predicate, terms and exceptions. Event-specific target registries cannot authorize
ordinary scoring or invalidate current publications. Their bounded schema readers
remain only for retained-fixture inspection; the unreachable event-specific
admission and dependency implementations have been removed.

NFL and NHL spread/total inventory checks both route through
`normalization/reviewed_winner.py:line_inventory_gaps`, then its shared
`inventory_gaps` identity conflict checker. `nfl_lines` and `nhl_lines` retain their
sport-specific event and score rules. Winner-only events are excluded from line
review rather than subjected to a second, conflicting identity policy.

The unused `storage/comparison_board.view_bundle` identity wrapper and
`prophetx_verify.ResponseLike` adapter have been removed. Current selected reads
use `ReadContext` and the bounded selected-frame owner; retired archive operations
continue to refuse explicitly. Applied migrations, frozen packages, versioned
estimate policies and explicitly injected research/preview routes remain supported
contracts, not ordinary-runtime fallback implementations.

Keep state owners cohesive, transports independent and current API versions explicit.
The launcher and `python -m app.dashboard` enter through `opportunity_board`,
which delegates routing to `multi_game_server`. The former fixed-port
`dashboard/server.py` router and its separate scan frontend have been removed.
Current routes share `request_guard` and `local_security`; source configuration
belongs to `current_policy`, loaded by the independent data runtime. App-only
operation cannot silently accept an unused source configuration override.

Retained session helpers, finite capture controllers and the explicitly isolated
synthetic collection server remain separate supported research tools. Their
callers use retained projections or disposable environments; they are not
fallbacks for current SQL boards. Preview pages still share
`dashboard/static/style.css`. Frozen source manifests describe historical
packages and are not inventories of the current checkout.

The retained board v2 API traverses the canonical-game catalog in pages of
at most 50 games and 8 MiB, with expected-revision checks and total-byte guards.
Sports rows and account and configuration records have independent lifetimes.
[Development](development.md)
explains checks and frontend composition; [configuration](configuration.md) covers
storage/account limits and operation. [Offline pricing](offline-pricing.md) and
[opportunities](offline-opportunities.md) document separate research contracts.

## Acquisition and publication

SportsGameOdds discovery stores the request scope and received pages before
catalog publication. `PregameOwner` starts ordinary trading independently of capture workers. The discovery traversal and the early and T−10 experiment
checkpoints have independent clocks and admission guards. Native bulk discovery
builds metadata in an owned CPU process per source and replaces books by exact
source, event and market identity. Cancellation joins active calls and child
shutdown. Receipt disposition, current rows and downstream publication each
have their own commit or completion boundary.

See [acquisition](acquisition.md) for ownership, capacity and completeness limits.

## Shared policy and view ownership

| Domain | SSOT module/file | Why authoritative | Known callers |
| --- | --- | --- | --- |
| Pregame ranking methods, labels and calculation | `app/storage/pregame_ranking.py` | Owns the method catalog/default, exact SQL expressions and wire/display presentation. `catalog()` generates browser metadata through the existing asset build; the browser does not maintain a second method list. | `current_pregame.read`, generated `pregame-ranking.js`, `pregame.js` and `pregame-math.js`. |
| Monitor/Live cadence, settings and operational object limits | `app/collection/activity_mode.py` | Owns validated durable viewing intent, clock/default projection and returned-event ceilings. The ordinary SQL service selects `ActivityCollector`; status and budget-delay diagnostics use `operating_budget()`, while admission reads the same limits. Provider account, quota, reservation and Stop/hold guards remain independently stricter. | `activity_mode_api`, `current_pregame_api`, `activity_collector.budget_admit` and collector scheduling/diagnostics. |
| Personal appearance contract | `app/dashboard/appearance_policy.py` | Owns the approved starter palettes, default, modes and validation patterns. The existing asset builder emits `appearance-policy.js`; SQLite validation and browser cache/server-response validation use the same contract. | `Appearance.read/save/validate`, generated metadata, `prism-theme.js`, `prism.js`. |
| Theme color derivation and contrast | `app/dashboard/opportunity_static/current/prism-theme.js` | Computes every applied token, including accent text color. The interaction controller no longer maintains a second luminance calculation. | `prism.js`, theme preview, saved theme application and system-color changes. |
| Source lifecycle and current-row withdrawal | `app/comparison/game_phase.py::sgo_event_status` and `app/storage/sportsgameodds_reference.py::apply_event_lifecycle` | Normalizes sporting evidence and commits lifecycle changes under the ingestion writer transaction. The worker's page filter preserves notices while excluding post-start prices; it does not implement a second persisted lifecycle. | Source ingress, current board reads and journal source sampling. |
| Saved quote identity and correction transactions | `app/dashboard/bet_journal.py::Journal` | Owns canonical manual identity, original snapshots, revisions and SQLite read/write transactions. API and browser actions delegate persistence to it. | `bet_journal_api`, manual Save, opportunity observation and export. |
| Reported trade validation and stake-only fill derivation | `app/dashboard/bet_journal_trade.py` | Owns actual price/stake/fee validation and derives fills from frozen quotes using the existing fee engine. Journal preview and correction pass their clock explicitly; these helpers perform no storage writes. | `Journal.preview`, `Journal.update`; existing helper imports through `bet_journal` remain available. |
| Test inventories and selection | `scripts/ci/suites.json`, `scripts/ci/python-policy.json` and `scripts/ci/postgres.py` | Own the extended suites and exclusions. `affected.py` selects local change owners. `fast_checks.py` selects focused contracts for the personal release. Both use the same disposable SQL runner. | Local checks, full validation and the personal release. |
| Aggregate provider and phase configuration | `app/collection/current_policy.py` and the committed `data_runtime.config` | Validates provider choices and Live defaults. Read-side code passes the provider from its committed runtime snapshot into publication identity and desk update cursors. | Collection workers, SQL publication, desk reads, Coverage, Scanner and Raw Odds. |
| PostgreSQL socket and outage cache partition | `app/storage/store.py::socket_directory` | Resolves and validates the same absolute socket for PostgreSQL connections and the corresponding last-known desk cache. | Storage connections and the ordinary app launcher. |
| Comparison evidence leases | `app/storage/comparison_snapshot.py` | Owns two-hour renewals and bounds explicit selections using the PostgreSQL clock. Result and input timestamps renew together. Evidence tokens retain exact published revisions independently. | Manual refresh and recalculation, saved reads, and current Details. |
| SportsGameOdds discovery scope | `app/collection/sportsgameodds_worker.py`, `app/collection/sportsgameodds_adapter.py` | The worker builds the exact request used across a cursor walk. The adapter owns the supported leagues and page bounds. | Worker, transport, checkpoint restore, accounting and SQL admission. |
| The Odds API featured market keys | `app/collection/current_aggregate_policy.py` | Maps the product market families to their provider request keys. | Configuration, scheduler, quota declarations, quote admission and coverage reporting. |
| Persisted current event and contract identity | `app/storage/current_rows.py` | Builds the identifiers used to persist and find exact event and contract rows. | Admission, desk overlays, ordinary publication, Scanner and Coverage. |
| Ordinary page and API routing | `app/dashboard/workspace_routes.py` and `app/dashboard/workspace_app.py` | Mounts the four workspace destinations and handles saved links. The pregame API and retained readers have independent handlers. | `opportunity_board`, workspace navigation and saved bookmarks. |
| Desk and replay phase selection | `app/dashboard/snapshot_display.py` | Applies the pregame boundary consistently to selected rows and related games and pairs. | Current and captured snapshot reads, replay lists and replay details. |
| Best sportsbook payout and two-sided de-vig | `app/comparison/sgo_reference.py` | Owns the book order, tie-break, exact American-price parsing and normalization of a qualified pair. | Settlement-reviewed SGO reference, direct public book estimates, Browse odds and same-frame SGO baseline. |
| Desk sportsbook line selection and enrichment | `app/dashboard/desk_sportsbooks.py` | Matches sportsbook prices to the exact displayed live line and applies live freshness. | Live snapshot list and Quote Quality. |
| Joined thread cancellation | `app/owned_work.py` (`joined_thread`) | Owns result/error-as-data, repeated-cancellation joining and error precedence in one implementation. | `collection/bulk_checkpoint.py::owned_thread` and the raw API's `joined` binding; checkpoint, ingress, accounting shutdown and raw read/export operations. |
| Safe failure details | `app/diagnostics.py` | Builds class/frame-only diagnostics without messages or payloads. | Shared completion helper, runtime, storage and disposable calculation workers. |
| Retained Raw Odds controls | `app/dashboard/opportunity_static/current/raw-odds.js` and its `raw-odds.html` shell | Owns received-price filtering, pagination, selection and loading state for the retained reader. | Retained readers and `tests/test_raw_odds_controls.cjs`. The ordinary `/raw-odds` bookmark routes to Data. |

The checkpoint `owned_thread` import remains supported because acquisition,
ingress and accounting owners actively use it. It and the raw API binding supply
only diagnostic identity; neither implements a second cancellation policy.
Subprocess termination, process-pool accounting and retained read queues retain
their separate ownership protocols. They must not be replaced with the thread
helper without preserving their authority, capacity and cleanup contracts.

The retained raw reader exposes original observations. Data's positive EV and
arbitrage views own financial filtering. The stored and Scanner bundles and
retained-session readers have their own API and fixture contracts.

Browser ranking controls and explanations import metadata generated from
`pregame_ranking.py`; the frontend build checks that generated module for drift.
The supported `score` ranking uses the shared catalog. Unknown calculation-detail
kinds fail explicitly.

Ordinary `CurrentService(database_mode=True)` selects `ActivityCollector` after
initializing its guarded account window. `activity_mode.py` defines discovery
clocks and object limits. Saved Live intent does not drive repeated paid requests.
`SchedulePolicy`, `PREGAME_TARGET` and `budgeted_policy` serve the non-SQL research
and test path. `scripts/replay_comparison_net_inputs.py` uses that service with
both acquisition flags disabled.

Saved preference labels remain bounded lowercase identifiers rather than a
foreign key into today's palette list. The persisted colors determine appearance;
an older/custom label remains valid without rewriting owner records. Browser
storage is a cache, SQLite is the durable owner, and invalid cache shapes no
longer count as valid server preferences. First-paint CSS colors and the existing
cache fallback during an unavailable API read remain supported startup behavior.

Saved `line`/`quote_key` links and compatibility API endpoints resolve to current
exact reads. Retired amount/mode queries return HTTP 410. Journal legacy-ID lookup
preserves saved decisions and corrections. `PregameOwner` also starts
`OrdinaryOwner` for independent research, Coverage and Scanner work.
