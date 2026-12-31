# Discovery and saved-game collection

The background data process collects SportsGameOdds (SGO) prices before
kickoff. Open **Admin → Investigation tools → Collection diagnostics**.
Under **Collection schedule and scope**, find the next discovery and its
interval. **Sources and publication** shows provider state, and
**API usage and holds** shows reported usage and unresolved exposure.
Data shows received odds and frozen checkpoints. Paper Trading shows
simulated results. Admin → Support opens earlier policy evidence. [Workspace guide](personal-data-workspace.md)

## Controls and scheduling

Three activities share the request and object budget.

| Activity | When it is eligible | What it produces |
| --- | --- | --- |
| League discovery | By default at :20 and :50 each hour, with a 24-hour pregame horizon | Pages of event and market evidence. One configured league and start cutoff applies across a cursor traversal. |
| Working-price refresh | Hourly until 60 minutes before kickoff, then every three minutes until kickoff | An exact event-ID check for current sportsbook references. Within two hours of kickoff, requests include alternates one game at a time. Farther out, paced turns also request alternates when the working allocation allows. A busy turn can batch up to three main-line events. |
| Frozen research captures | Once early for a newly eligible game and again at its scheduled T−10 checkpoint | Independent research snapshots with their own cutoff and receipt evidence. The study uses the shared request slot when available. |

Discovery updates main prices. Rediscovering the same scheduled matchup
preserves its working deadline because discovery omits alternate lines.
A distant game served by a main-only batch gets its own alternate turn
when it reaches the front again and single-event pacing permits. After an
isolated oversized ladder, the next due turn requests main prices alone.
A new process starts from retained receipts. Scheduling hints never
advance the price clock or change the stored decision.

Use the latest working receipt, exact poll or considered attempt to calculate
the next due time. A game starting at 8 PM and checked at 6:30 PM is due
at 7 PM, then at 7:03 PM if the check completed at 7 PM. A check at 6:59 PM
makes the next one due at 7:02 PM. A check due at kickoff is skipped.

These times are targets. A due request can be delayed by budget,
account pacing, request limits or other scheduled work. An overdue check does
not change the source clock or withdraw a price. Global Stop, source pauses,
changed scope, archive pressure, and a started or cancelled game can prevent a
request. Bounded postgame results follow-up runs separately. Ordinary SGO odds
collection is pregame-only, including when older configuration sets
`live_enabled`. Opening or refreshing the browser reads stored data and does
not start provider requests.

A restart can claim a recent discovery slot once. Older missed startup slots
are skipped. An overrun or budget delay can coalesce overdue slots before the
worker returns to the fixed schedule. Incomplete traversal stays partial.
Unknown charges retain their exposure. Regular turns serve the oldest due
games. Between turns, the oldest due final-hour game can use unspent
working credits after the 15-second request gap. The collector checks the
current schedule and budget again before dispatch. Independent paper
verification still requests a fresh price and leaves this schedule intact.
In-flight requests, ledger charges, holds and source controls govern
dispatch. Scheduled research alone cannot delay ordinary refresh or recovery.

The installed app exposes read-only status at `GET /api/workspace/collection`,
`GET /api/admin/status`, and the compatibility
`GET /api/admin/activity-mode`. Owner Stop, Resume and source pause use the
[protected collection controls](contracts/predict-admin-1.md).

## Provenance and calculations

Each admitted page retains its collection mode and run identity, scope, settings
revision and completion state. A Monitor run completes after its discovery
traversal. Delayed or interrupted runs stay partial.
Source, receipt and retained-observation clocks remain distinct.

Current working prices and frozen captures retain their own evidence clocks.
A new capture or recalculation never renews an original quote timestamp.
Kickoff, explicit withdrawal and sporting status govern current eligibility.
Data can still show saved receipt and capture history after an offer leaves
the current board. [Receipt and raw input evidence](raw-prices.md)

## Budgets and retention

The mode collector caps returned-event objects at 300 per rolling 15 minutes and
16,800 per rolling day. These counters are distinct from Odds API credits.
Stricter provider-account pacing, reserves, holds, interrupted exposure, request
rates, reset rules and source controls still apply. Wider discovery horizons
consume more allowance. Budget-delayed runs remain visible rather than being
labeled fresh, complete captures.

Predict's SGO ledger accounts for returned top-level event objects and uses
a minimum charge for an empty response. League discovery includes saved games
that the provider returns. Filtering them after receipt does not reduce the
charge. Discovery and the early checkpoint are distinct guarded requests.
See [SportsGameOdds operations](sportsgameodds-operations.md#collection-and-budget)
for account usage and request reconciliation.

Every collected snapshot, including unchanged inputs, is staged durably and
exported with source clocks and calculation evidence. Export verifies hashes and
read-back before acknowledging staging. Verified gzip shards have no automatic
expiry deletion; working cohorts are pruned at kickoff.

Retention status reports staged bytes, verified/skipped observations, oldest
staged age and last verification time without exposing archive paths. A 32 MiB
staging backlog pauses new acquisition. Historical gaps remain disclosed but do
not permanently block collection after the backlog drains. Export preserves
512 MiB of destination free space; finite storage still requires capacity planning.
A host archive is not an off-host backup.

`deploy/configure-retention.sh` preserves an existing owner destination. To export
staged records without waiting for shard age, use:

```sh
.venv/bin/python -m app.storage.odds_archive_export --flush
```

See [archive operations](odds-archive-operations.md), [source configuration](configuration.md)
and [deployment](hetzner.md). Delayed feeds, available depth, sustained collection
cadence and actual fills remain separate limitations; see [liquidity](liquidity.md).
