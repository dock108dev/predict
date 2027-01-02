# Configuration and operation

Start with the [README quickstart](../README.md#requirements-and-quickstart).
The local app listens on loopback and reads from a dedicated socket-only
PostgreSQL cluster. The app and collector run as separate processes.

## Saved odds

Open **Data → Market history** to find saved markets and acquisition evidence.
The capture determines which prices, clocks and calculations you can inspect.
See [Data](personal-data-workspace.md#data) and [raw prices](raw-prices.md).

## Source configuration

<a id="saved-review-and-live-collection"></a>

Copy [config/current.example.json](../config/current.example.json) to
`.local/predict-current-config.json` before starting a collector. Validate it
with `.venv/bin/python scripts/opportunity-board check-config`. Validation
requires only the configuration file. To select another file, pass
`--current-config PATH` to both `check-config` and `start --role data`. Use a
regular JSON file no larger than 8,192 bytes. If the selected path is missing or
is a symbolic link, choose the actual file or copy the sample to a new regular
file. For invalid JSON, use the reported line and column. Prepare and validate
the intended file before starting data collection. Starting the collector
without the default file can select acquisition-enabled defaults.

| Setting | Purpose |
| --- | --- |
| `enabled` | Enables acquisition. The sample leaves it off. |
| `aggregate_enabled` | Enables the selected metered route when acquisition is enabled. The sample leaves it off. |
| `aggregate_provider` | Set `sportsgameodds` to select SportsGameOdds. Omission or `disabled` leaves paid sportsbook acquisition off. A retained `the_odds_api` selection reports that source as retired. |
| `sports`, `families` | Base scope. Supported sports are NFL, NCAAF, NBA, NCAAB, MLB and NHL. Families are `moneyline`, `spread` and `total`. Listings vary by source. |
| `native_sports`, `native_families` | Optional native-source overrides. Absent or empty overrides inherit the base scope. |
| `aggregate_sports` | Optional aggregate sport override. An absent or empty list inherits `sports`. |
| `live_enabled` | Legacy in-game option for supported native/research routes. The sample and omitted setting select pregame only; ordinary SGO Monitor/Live collection remains pregame-only regardless of this flag. |
| `direct_kalshi_enabled` | Controls the older direct Kalshi adapter. Its working-price route can use SGO when that adapter is disabled. |
| `direct_polymarket_us_enabled` | Controls the older direct Polymarket US adapter. The independent Dashboard collector can still acquire from the native API. Use the `polymarket_us` source pause in Administration to pause both paths. |

Ordinary SGO discovery and new checkpoint requests exclude the SGO `polymarket`
book. Historical captures preserve the original `polymarket` bookmaker identity
and their actual request and response. Current Polymarket US prices come from
the native API wherever the native feed has an eligible quote.
Existing global Stop and source pauses remain in force. See the
[native trading sources](native-trading.md#source-authority-and-capture-policy)
for the Dashboard collector's evidence and transport rules.

## Editing fee rules

The current pregame fee rules live in the existing PostgreSQL
`public_fee_schedule.state.pricing_rules` records. Source verification receipts
remain in those same records. View fee assumptions in **Calculation controls**
(`/admin?section=calculations`) and applied terms and cashflows in the selected Dashboard quote.

```sh
.venv/bin/python -m app.fees.catalog seed
.venv/bin/python -m app.fees.catalog export > /tmp/predict-fees.json
```

`seed` copies applicable reviewed terms for venues that have no configured rules.
It preserves existing edits. A successful `{"seeded":[]}` means no new
eligible rules were added. An export with `"venues": {}` has no editable
rules. Check the [reviewed terms and applicability](fee-coverage-policy.md#current-pregame-applicability)
before entering coefficients. When the export has the rules you need, edit the
JSON and apply it atomically.

```sh
.venv/bin/python -m app.fees.catalog import /tmp/predict-fees.json
```

Each rule defines its formula, decimal-string coefficient, multiplier, balance
precision, quantity increment, optional league override, effective interval,
source URL and account/conservative profile. `set-rate VENUE RULE_ID RATE` changes
one rule coefficient. The existing engine owns the supported formulas and
rounding; rates and effective schedules are data.

Edits validate before writing and enqueue only affected venue occurrences.
Future cutovers take effect without a new source receipt. A configured interval
gap withholds that fee calculation rather than using a packaged fallback.
Known account failures and native product applicability still govern configured
rules. Private account evidence and credentials stay outside exported fee rules.

The [configuration validator](../app/collection/current_policy.py) defines bounds
and types. With Live off, a game leaves current results at verified kickoff or
earlier withdrawal. Saved pregame evidence can still be inspected. The web
app reads the selected provider and Live setting from the committed data
runtime.

The background worker shares its SportsGameOdds budget across fixed-slot
discovery, targeted working-price refreshes, and early and T−10 research
captures. Read the [active collection schedule](monitor-live.md#controls-and-scheduling)
for the cadence and what each request updates. **Admin → Investigation tools → API usage and holds**
shows account usage, holds and pacing. SportsGameOdds accounting stays
separate from The Odds API’s retained reservations and unresolved charges.
[SportsGameOdds operations](sportsgameodds-operations.md)

The optional collection flag `experiment_capture_enabled` defaults to true.
Set it to false in a disposable configuration to run ordinary market acquisition
without scheduling study captures or study depth jobs. The Dashboard still
uses the same venue clients, ledger, controls and stored quotes.

## Start and stop

Run these commands from the repository root after setting up the intended
configuration.

```sh
.venv/bin/python scripts/opportunity-board start
.venv/bin/python scripts/opportunity-board status
.venv/bin/python scripts/opportunity-board stop
```

The launcher starts the database and both roles by default. Use `--role app`
or `--role data` to manage one process. For the app, `--port PORT` is the
starting point when looking for a free port. Starting an already running process
reuses it. Restart the collector after changing the configuration or credentials.
Restarting the web app leaves collection and shared calculations running.
Source pauses, global Stop, and accounting holds persist across collector restarts.
[Runtime contract](data-app-runtime-contract.md)

For foreground development, start PostgreSQL and migrate the schema, then run
the needed roles in separate terminals.

```sh
scripts/project-postgres start
.venv/bin/python -m app.storage migrate
```

```sh
.venv/bin/python -m app.dashboard.opportunity_board --port 8783
```

```sh
.venv/bin/python -m app.collection.data_runtime --current-config .local/predict-current-config.json
```

Ctrl-C stops the foreground role. PostgreSQL stays running until
`scripts/project-postgres stop`. The project state under `.local/` includes
stored data, controls, and provider accounting.
For foreground or container operation, `PREDICT_DB_SOCKET` can select an
absolute PostgreSQL socket directory. The local default is `.local/pgsocket`.
Current desk reads fail closed if the reader cannot validate committed price and event evidence. Saved captures remain separate.

### Reading current operating status

**Admin → Paper Trading** shows whether new comparisons can proceed. A
fresh worker can still have a blocked queue. Open **Paper Trading controls
→ Delivery and capacity** for the last consumed delivery, last completed
comparison, outstanding queue, oldest wait and remaining capacity after
reserves. An automatic continuation can be waiting for its first delivery.
Use **Inspect halted period** for the affected period and **Recent issues**
for earlier events. A historical failure can remain after checks resume.

**Admin → Preferences** owns simulated Stop and Enable. **Collection
controls** manage acquisition and individual source pauses. **Novig Paper
controls** manage separate signed Paper orders. Read the current state
again after an unconfirmed command. **Investigation tools → Calculation
controls** changes the shared fee setting. The simulation requires fees.
Editing future triggers under **Paper Trading → Settings** leaves these
controls unchanged. Refresh keeps an open draft. A new period or rule
version invalidates the preview, so compare the draft before following
**Read active version**.

## Credentials

The launcher uses a minimal process environment. Native credential loaders
read supported macOS login Keychain items.

| Source | Keychain service / account | JSON fields |
| --- | --- | --- |
| Kalshi | `prediction-arb.kalshi.production` / `market-data` | `key_id`, `private_key` |
| Polymarket US | `prediction-arb.polymarket-us` / `retail-api` | `key_id`, `secret_key` |
| Novig signed in-game stream | `prediction-arb.novig.v3.production` / `market-data-read` | `key_id`, `private_key_pem` (Ed25519) |

Use the service as the item's name and the account from the table. Store a
single JSON object as the password. Encode PEM line breaks as `\n` inside
the JSON string. On macOS, you can enter that JSON at the password prompt
after running `security add-generic-password -s prediction-arb.kalshi.production -a market-data -w`.
Check each feed independently in **Admin → Investigation tools → Collection diagnostics → Sources and publication**.

For SportsGameOdds, place one `SPORTSGAMEODDS_API_KEY` assignment in a private
`.env` at the repository root. Use [.env.example](../.env.example) as a template.
Keep the file untracked, owned by the user running the collector, and set
`chmod 600 .env`. The retired provider’s recorded credentials and ledger stay in
local storage for continuity of the historical record.

Stop the data role before changing credentials, then restart it with the
same source config. Keep provider keys out of command arguments and logs.
Saved inspections require no provider keys. [Credential loading](security.md#providers-files-and-processes)

### Novig Paper execution

For signed play-money verification, load `NOVIG_PAPER_TRADING_KEY_ID` and
`NOVIG_PAPER_TRADING_KEY_FILE` into the server process through its private
environment. The file variable points to an absolute path to the Paper
trading subaccount's PEM, readable by that process. Novig Paper, production
market data and the disarmed Novig Live configuration each use their own
connection. [Novig environments](https://docs.novig.com/api/environments)

On the guarded host, place only the scoped Paper trading key in
`/srv/predict/novig-paper/trading.pem` with owner `10001:10001` and mode
`0400`. The parent key directory uses owner `10001:10001` and mode `0500`.
The optional root-owned `/srv/predict/novig-paper.env` uses mode `0600`.
Set `NOVIG_PAPER_TRADING_KEY_ID` there from the matching private connection
metadata and set `NOVIG_PAPER_TRADING_KEY_FILE=/run/predict-novig-paper/trading.pem`.
Compose passes these settings and mounts the PEM directory read-only on web.
Stage changes through a private stream or file transfer, then apply via the
guarded release. **Admin → Investigation tools → Novig connection → Recheck Novig Paper** runs one bounded signed
read. Ordinary Paper controls show the saved status, last successful check and
retained fill evidence. A rejected or timed-out check updates the status and
preserves the fill. The production-book study uses its existing collector
credentials and schedule.

For an existing signed automation, **Admin → Novig Paper controls → Win $25
automation → Stop Paper orders** fences new submissions across configuration
edits. This control is independent of simulated [Paper Trading](paper-trading.md)
and Live authorization. Already claimed attempts
remain eligible for signed reconciliation. The worker runs with the web role
and its Paper key. The collector writes the handoff with the frozen decision.

The Paper worker independently verifies the Paper event, selection and book.
It uses a fill-or-kill limit for the full number of contracts needed to win
$25 net at the worst allowed fill price and fragmented fees. The modeled
ticket's all-in amount caps the order. Stricter saved risk settings also
apply. For a configured daily loss cap, this play-money path conservatively
counts cash spent that Eastern day as at risk. **Admin → Support** links a saved campaign ticket to
its decision and retained Paper disposition.

Open exposure includes the maximum debit for unresolved submissions and the
actual cost plus fees for ungraded fills. A current grade releases the open
amount only for the exact frozen ticket and occurrence. A rescheduled game
can retain an earlier result. Grading the original ticket does not settle a
different selection. A disputed result reserves the fill again. Grading does
not restore daily capacity before Eastern midnight.

After expiry or retirement, a claimed dispatch without an acknowledgment
stays tied to its original campaign. Preserve the order intent, outstanding
exposure and Stop. A confirmed submission can still await reconciliation.

For a separately authorized signed check of an existing intent, use the
original intent ID on the appropriate server. This contacts Novig.

```sh
python -m app.research.novig_paper_smoke --reconcile-intent <saved-intent-id>
```

This form requires a dispatched intent and uses signed reads to match the
order and fill IDs to the wallet debits for cost and fee. The Paper panel shows
the saved fill details when the current connection can reopen the order.
[Novig order and fills API](https://docs.novig.com/api-reference/execution/place-an-order)

## Dashboard alternate odds

Use the optional shared file `.local/dashboard-alt-odds-limit` (deployed
as `state/dashboard-alt-odds-limit`). Enter one positive integer from 100 through
100000. The default is `500`. For example, `400` keeps alternate spread and
total asks from −400 through +400 inclusive. For local overrides set
`PREDICT_DASHBOARD_ALT_ODDS_LIMIT` to the same value for both processes.
The environment takes precedence. Apply changes on the next coordinated restart,
preferably between studies so their coverage periods remain comparable.

The [Dashboard offer query](../app/storage/native_trading_dashboard.py)
compares the exact posted ask before fees and rounding. At 500 the range is
1/6 through 5/6 of payout. A 16¢ alternate on a $1 contract is outside, and
17¢ is inside. Check each side separately. Moneylines, main lines, unknown
roles and missing asks bypass this cutoff. The exchange role takes precedence.
If absent, the Dashboard uses complete paired sportsbook evidence.

The same selection feeds Dashboard pages, live updates and new main-first
readings. An excluded pin receives a removal notice without a price.
Changing the visible odds filter cannot restore excluded alternates. Other
ranking, purchase, fee and verification rules still apply. Raw feeds continue
so an ask can return on its next update. The cutoff does not reduce SGO object
charges or rewrite prior readings, receipts or decisions.

## Calculation settings

Dashboard uses the posted-price model. In `/admin?section=calculations`,
**Include fees** changes the fee assumption for current calculations. The $1 default
ranking minimum counts displayed purchase dollars at the best ask. The
default stake for stake-based calculations remains $25. For a supported native quote, the
inspector can model a $25, $50 or $100 net win at the posted ask and show the
stake and size required. [Dashboard sizing and evidence](personal-data-workspace.md#dashboard)

Existing evidenced account facts may be supplied in
`.local/trade-fee-account-facts.json`; they remain private and are not created by
page loads. Where documented applicable charges vary and an exact account case
is unresolved, the current calculation uses the highest applicable documented
charge and records the conservative choice in fee details. Missing mandatory
terms exclude the opportunity rather than defaulting to zero.

Research, Arbitrage and historical replay retain their separately labeled math
settings. Account connections and execution modeling are backlog work.
[Calculation policy](benchmark-ev.md) · [Fee applicability](fee-coverage-policy.md)

## Storage and recovery

The collector writes transactional market data and publishes committed comparison
results. Current prices preserve their source and receipt clocks. Pinned or saved
evidence can outlive current eligibility. Long-term archiving is opt-in and covers
admitted pregame observations. See [storage ownership](storage-ownership.md) and
[archive setup and verification](odds-archive-operations.md).

Applied migration files and their checksums are immutable. Keep accounting
records, unresolved holds, and Stop state through restarts and upgrades.
Use the documented recovery commands for the intended database and scope.
A missing receipt leaves its charge unknown. [Failure recovery](error-handling.md) ·
[Admin API](contracts/predict-admin-1.md)

## Acquisition capacity and authority

Native event and discovery limits bound work. They do not describe the complete
provider universe. `markets_per_source` sets the publication chunk size.
Source-byte and RSS limits come from the loaded config. Aggregate alternate
requests also require the scoped local authority in
`.local/predict-alternate-authority.json`. Account windows, quotas, reserves,
holds, and Stop apply independently of that authority.
[Acquisition boundaries](acquisition.md)
