# Admin API: predict-admin-1

`GET /api/admin/status` and compatible `GET /api/admin/current` project local
source, quota and issue state. Reading them does not dispatch provider requests,
consume credits or trigger recovery. The installed browser exposes collection
controls in **Admin → Collection controls**. The overview is `/admin`, with
`/admin?section=t-10` serving the T−10 trail. See the
[workspace bookmarks](../personal-data-workspace.md#bookmarks-and-preserved-capabilities).
`GET /api/admin/activity-mode` remains readable for compatibility. The
installed app exposes collection commands through `POST /api/admin/current`.

`POST /api/admin/current` uses the shared same-origin JSON boundary and service
ownership rules for pause, Stop, guarded recovery and explicit aggregate refresh.
Refresh chooses its own sport scope without changing automatic scope or scheduled
due times; it uses the same ledger and affordability checks. Recovery preserves
spend, reservations, consumed attempts, uncertain charges and due times.
Native-only configuration stays aggregate-disabled during recovery.

## Conservative accounting recovery

The supported owned action is `recover_accounting`, with exact `runtime_id`, `candidate_digest`, `recovery_id`, and `covered_attempts` hashes. An inactive safely finished aggregate worker, exact expired uncertainty, current unchanged account/reset/credential evidence and ordinary ownership/resource/clock/cleanup gates are required. It makes one bounded no-retry independent `/v4/sports` balance observation. The transaction creates separate versioned authority and evidence; the original charge remains unresolved. Native collection remains independent. Failed evidence or an unrelated pause cannot be cleared by this action.

Quota projections add `held_uncertain_credits`, `covered_uncertain_attempts`, `recovery_authority`, `independent_balance`, `recovery_probes`, and `blocking_reason`. `reserved` includes all unresolved/reserved exposure and any confirmed charge whose inclusion in the latest balance is unproven. `available` subtracts that exposure and the existing reserve from the latest authenticated remaining balance. Original receipt/charge provenance and independent balance provenance remain separate. During an active owned request, the projected blocking reason applies to starting another dispatch; that request can still finish and reconcile through the ownership-bound lifecycle. No GET starts an observation or extends coverage. See [operation and recovery](../configuration.md#storage-and-recovery).

SportsGameOdds status reports the latest account check at
`sources[].metrics.account_admission`. `reason_code` is the admission outcome.
When available, `fact` identifies the specific failed comparison and
`usage_observed_at` identifies the observation used by that comparison.
Interval checks can also name the interval, metric, and retry time. A refusal
before reservation has no paid receipt or charge. A protected task can retain
its admission fact with the capture outcome even after the latest source status
changes. Only the typed diagnostic and its clock are carried into this audit.
The compact workspace collection status exposes them as `admission_fact` and
`usage_observed_at` while the account check is blocking the reference feed.

## Issues and resource bounds

Issues use provider/category/code plus exact scope/attempt/affected venues for
deduplication. First occurrence is preserved; last time/count advance. Different
attempts or affected venues remain distinct. Retention is bounded by configured
record and byte limits (defaults: 200 records and 1 MiB).

Persistence uses private temporary files, fsync and atomic replacement. Failure
blocks safe recovery rather than inventing clean state. Returned advice is
regenerated from the local safe vocabulary; credentials and raw provider payloads
are excluded. Historical issues retain their recorded provenance and cannot
become a current observation.

Current operation shares the [current state contract](predict-current-1.md).
See [configuration](../configuration.md), [security](../security.md) and
[failure recovery](../error-handling.md) for supported controls and limits.

## Data-flow audit runner

Run the versioned `predict-data-flow-audit-1` reader with the same PostgreSQL
identity and local state mounts as the web role. Use UTC or an explicit offset
and supply the verified full revision of the installed web image.

```sh
python -m app.dashboard.data_flow_audit \
  --start 2026-12-10T17:30:00Z --end 2026-12-10T18:00:00Z \
  --source novig --league NHL --page 1 --limit 25
```

`--game` accepts a source or canonical event identifier. `--offer` takes the
stable offer ID rather than a snapshot revision. The interval is start-inclusive
and end-exclusive. PostgreSQL sections sort newest first with stable identity
tie-breaks and page separately within the fixed query scope. Choose at most 24
hours, 50 rows per section, and 20 pages. `sections.*.state`, `reason`, and
`next_page` describe empty, partial, unavailable, and out-of-scope sections.
Use a fixed end for subsequent pages. Retention and late evidence may affect
later queries against an earlier interval. Responses are capped at 512 KiB.
An over-cap report asks for a narrower query through `response_byte_limit`.

The PostgreSQL reader uses the existing Admin read-only transaction, statement
and lock timeouts. Accounting is read from the existing SQLite ledger through a
read-only URI. Original response checks report manifest IDs and file presence.
Those checks do not read or export provider bodies. The SQL projection excludes
account identities, credentials, raw bodies, and control payloads. The runner
makes zero provider requests and schedules zero calculations. It can replay one
sampled recorded default-stake valuation from its committed book, reference and
fee terms. The replay runs in the audit read and cannot publish a price or a
paper decision.

`sections.offers` carries exact venue, event, market, side, line, reference input
IDs, offer revision, source and commit clocks, and `first_missing_stage`.
`sections.accounting` and `sections.research` carry independent request attempts,
resolved/held charges and research outcomes. Absence of a body is a retention
outcome. It does not establish absence of a receipt or a charge. The
`sections.paper` timeline is keyed by campaign, game, schedule revision, and
T−10 target. The T−10 trail contract below describes its assessment and
decision evidence. Request, read, and decision clocks can be missing
independently.
`sections.novig_attempts` is a bounded recent sample from the collector heartbeat.
Reports include their denominators. A median is a sample statistic, and the
worst observed case is identified by revision. Published SQL time and HTTP
response time represent different stages.

For observed sessions, save the browser's bounded `predict-dashboard-*` and
`predict-inspector-*` performance marks to a local JSON array and pass
`--foreground-evidence path.json`. Each observed operation carries an ID,
returned board publication ID, adopted offer revisions, and browser-local
response-to-visible duration. A superseded operation has no visible frame.
Only matching revisions join the frontend witness to SQL. Without this capture,
the runner reports a historical consumption gap. It cannot infer paint from a
server response. The prepared landing frame proves only the versions present in
that saved page.

### Admin views

| View | Read the report fields | Explain these states |
| --- | --- | --- |
| Recent source health | `installed_revision`, `schema`, `health.heartbeat_at`, `health.feeds`, `sections.novig_attempts` | Missing heartbeat, intentionally paused collection, an attempt waiting to dispatch, source receipt delay, and an accepted receipt. |
| Filtered audit summary | `scope`, `sections.*.state`, `sections.*.next_page`, `counts`, `latency_ms`, `originals.gaps`, `evidence_gaps` | Empty scope, expired retention, storage refusal, time/row/response limits, and an insufficient live sample. |
| Game or offer timeline and JSON export | `sections.offers.rows[].stages`, input and revision IDs, accounting attempt and receipt IDs, `sections.paper`, `sections.foreground`, `board` | Unresolved charge, unknown parse or admission disposition, reference or source gaps, delayed board, and unavailable browser evidence. Export the exact displayed report and its scope. |

## T−10 trail

`GET /api/admin/t-10` lists the retained occurrences. Filter by `event_id` or
`game_id`, with optional `campaign_id`, `schedule_id`, and offset-qualified
`target_at`. All reads use the existing private Admin boundary.

`assessment_state` describes the paper screening evidence. `first_assessment`
holds the first recorded screening. `latest_assessment` advances when screening
counts, exclusion reasons, or exact witnesses change. Each can show the
dispatcher wake, due selection, snapshot and input-read clocks, and assessment
time in `checked_at`. Older rows can supply a retained snapshot-read clock and
exclusion counts with an unknown first assessment. `latest_read_failure` and
`latest_window_disposition` preserve known failures and other dispositions
separately.

The assessment includes matched, referenced, verified-main and qualifying
counts where recorded. An exact representative offer and exclusion examples
link to the receipt audit when their revisions are retained. A qualified offer
has the book, reference and commit-authority witness available at the decision.
`decision`, `decision_reason`, `decision_read_at`, and
`decision_committed_at` describe the terminal record. A closing pass can have a
blank terminal read time after the worker assessed the game in its window.
An absent assessment explicitly leaves the screening evidence gap visible.

`protected_capture` describes the independently scheduled SportsGameOdds task
and its recorded admission or capture outcome for that game, schedule and
target. Its deadline is T−9. A pending task past that deadline can report
`deadline_elapsed` even when the source never started a capture. The live
paper decision window ends at kickoff.
The trail and audit expose existing evidence without initiating acquisition,
accounting recovery, or paper writes.

## Private receipt audit

**Admin → Investigation tools → Quote trace** opens
`/admin?section=data-flow`. The incoming view summarizes the current page,
and each receipt shows its response, parse, admission, and publication
evidence. Open **Support → Earlier paper policies → T−10 trail** for earlier decisions by game. An exact Dashboard
offer can open the audit at `/admin?section=data-flow&revision=<offer-revision>`.

`GET /api/admin/data-flow` returns `predict-receipt-audit-1`. It shares the
owner access boundary and restricted, read-only database role. It opens
the accounting and original manifests read-only and checks exact original
file presence. Provider bodies and local browser evidence files stay outside
the HTTP interface. The existing CLI command and its version remain supported.

| Query | Meaning |
| --- | --- |
| `start`, `end` | ISO 8601 timestamps with explicit offsets. Supply both for a fixed start-inclusive, end-exclusive interval. Default to the latest 15 minutes. Limit to 24 hours. |
| `source`, `disposition`, `game` | Filter incoming receipts by source, parse or transport disposition, and any exactly resolved or requested game. Omit game to find responses without game identity. |
| `identity` | Exact incoming attempt, receipt, pull or digest within the selected interval. Equal digests can return several physical receipts. |
| `receipt` | Open one physical receipt by its namespaced ID. A raw SportsGameOdds attempt UUID is also accepted. Exact lookup is independent of the incoming time filter. |
| `revision` | Reverse-trace an exact 64-character offer snapshot revision, including a retained superseded revision. Mutually exclusive with `receipt`. |
| `page`, `limit` | Incoming or selected evidence page, up to 20 pages and 50 rows per page. Results are ordered by receipt time and exact ID, item locator, or committed revision time and identity. |

`sections.incoming` lists physical receipts. Receipt mode returns
`sections.receipt`, `sections.items`, and `sections.uses`. Reverse mode
returns the selected offer, `sections.reverse`, `sections.paper`, and the
prepared-board witness when it contains the exact revision. Board publication
and browser visibility have independent evidence. Each section carries its
state, reason, rows, and next page where applicable.
The T−10 trail's reverse links include the exact game. They can retain a paper
assessment link when the offer snapshot itself has expired.

Receipt outcomes separate transport, parse and accepted membership. The
denominator counts physical returned events for SportsGameOdds and returned
book entries on the native batch path. A malformed body can have an unknown
denominator. Valid empty, accepted membership and zero downstream writes
are separate facts. An absent requested ticker stays in scope evidence.
A transport-only HTTP error exposes its status, requested market and
recorded reason with an unknown item count.
`accounted_count`, `unaccounted_count`, `pending_count` and `last_stage`
describe the evidence retained for the denominator. A destination names an
exact revision only when the owning transaction or an immutable input
supports it. Reverse inputs can have different receipt and source clocks.
A frozen paper ticket joins by its recorded quote revision.

Accounting status and timestamps come from the provider ledger. Original
availability comes from the exact manifest and body-file metadata. A paid
checkpoint keeps its independent research outcome and can reach working
publication when the research save is refused. Historical SportsGameOdds
ledger entries and accepted membership remain readable. Historical native
snapshots can expose the book revision and original clocks with a physical
receipt identity gap.

The web reader uses Admin's statement, lock and temporary-file bounds.
Responses are limited to 512 KiB. A response cap or expired read gives a
typed error. The workspace keeps the last successful report dated and
scoped after a failed refresh, and ignores superseded responses. Export
downloads the exact successful response bytes, including page, scope and gaps.
The hosted reporting path makes no provider calls, schedules no
calculations, and submits no controls.

The collector caps new PostgreSQL audit relations at 64 MiB of measured
physical allocation. The high-volume stream receipt and item window is ten
minutes. The auxiliary receipt-to-offer index rotates after fifteen minutes.
Other supporting rows rotate after six hours. Reverse trace still reads
the exact retained offer and its original input clocks. A link can show
an expired or missing receipt. A dedicated gap record covers capacity or
observed writer refusal. The
original stores, accounting ledger, working prices, and frozen paper
records have their existing retention owners and clocks.
