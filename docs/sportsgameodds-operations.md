# SportsGameOdds operations

SportsGameOdds is a selectable aggregate collector. It supplies attributed
exchange prices and sportsbook observations alongside the independent Kalshi
and Polymarket US native streams. The example configuration selects it with
acquisition off. Follow the [configuration guide](configuration.md#source-configuration)
for credentials and opt-in.

## Collection and budget

Open **Admin → Investigation tools → Collection diagnostics**.
**Sources and publication** shows provider status. **API usage and holds** shows object allowance, reserves, charges
and outstanding requests. Use the provider-reported usage and account limits.
Keep SportsGameOdds and The Odds API ledgers separate.

Collection checks Stop, source pause, request rate, and the object budget before
dispatch. A request reserves objects before transport. If its charge is
unverifiable, it remains held or interrupted at its reserved exposure. A
difference in account-wide usage does not identify which request consumed it.
Use attributable provider evidence to reconcile an individual charge.
[Provider usage endpoint](https://sportsgameodds.com/docs/endpoints/getUsageData)

The worker treats `/account/usage` as rate-exempt. Balance reads do not
consume a local paid-request slot; event requests still reserve their durable
rate slot and object allowance before dispatch. Existing request history and
unresolved exposure are preserved.
[Provider usage FAQ](https://sportsgameodds.com/docs/faq)

The collector uses the finite request and object limits and current counts from
the account response for every reported interval. A missing reset time stays
unreported. The ledger carries the same exposure across calendar dates, and
an unexplained lower count requires reconciliation before dispatch. A reported
interval end can guide local pacing, while a new period requires fresh account
evidence. The provider's published quota period starts at first use.
[Provider quota FAQ](https://sportsgameodds.com/docs/faq)

Account status and failed checkpoint evidence report the specific failed check
when available, with its usage observation time. `provider_usage_below_ledger_floor`
means the monthly count was lower than usage already accounted for in that
ledger window. The existing recovery for an unreported reset requires two
agreeing authenticated zero observations within the configured recovery period
and the ledger's reservation checks. A protected capture uses the verified
window from its own usage read under the shared request lock. Its refusal
evidence links the exact logical pull and records whether transport started.

Local controls include a 10% account reserve and rolling operating ceilings
of 300 objects per 15 minutes and 16,800 per day. The shared ledger counts actual
charges and holds for every request. The working queue orders games by
due time and event ID. A game becomes due hourly until its last hour, then
every three minutes. An earlier turn between paced requests is available
only to final-hour games with remaining working credits. [Collection timing](monitor-live.md#controls-and-scheduling)
defines the discovery, working-refresh and frozen-capture schedules. Source
status reports deferred, failed or partial refreshes separately from the line
state. The Dashboard and Experiments show sportsbook evidence and account
constraints separately from native venue availability. A retry clock is shown
when the applicable guard supplies one.

## Paper experiment capture health

Open **Capture health** on the active paper experiment to check the last 24
hours or seven days. The panel refreshes while the experiment is open. The
collector already records each scheduled T−10 attempt and its outcome, so a
missed check remains visible after collection recovers or restarts. The JSON
link exposes the same dated evidence for auditing. The venue table summarizes
audited games, captured candidates and reported coverage gaps from saved
replays in the selected range.

Each window is checked against the saved game schedule, the sportsbook commit
deadline and the original venue receipt for that schedule. A missed sportsbook
pull and a venue receipt that could not be retained appear as separate issues.
An open checkpoint or a receipt still publishing shows pending evidence. The
counts describe checkpoints known to the scheduler. A range without recorded
checkpoints provides no evidence about undiscovered games.

## Discovery and refresh

League discovery keeps the same scope and start cutoff across its cursor walk.
A saved cursor resumes only for the matching query and phase configuration.
A parsed page containing another league records its response hash and actual
object charge. Source status reports `sgo_discovery_league_mismatch`, and the worker
keeps the last valid cursor for the next scheduled attempt. A rejected cursor
restarts the affected traversal. Exact event-ID refresh can span leagues.
Restart seeding applies phase, kickoff and terminal status before the schedule
limit. The truncation flag reports whether more eligible retained events exist.
Event refresh and discovery share the object budget. A single request for
ten games returning all ten costs ten objects. Fetching all required books,
sides and alternate lines for one game together costs one object. Count
repeated responses even when prices are unchanged. An empty response
costs at least one object. [SGO rate limits](https://sportsgameodds.com/docs/info/rate-limiting)

Scheduled refresh requests alternate lines for one event at a time within
two hours of kickoff. Earlier,
it does so when the daily allocation's per-event interval exceeds the last
working request duration plus 15 seconds of discovery headroom and no nearer game is due.
Otherwise it keeps main-line batches of up to three. A venue's main line
can be an alternate at every trusted book. The request may return neither
side of the exact line. Check `dashboard_reference_refresh.include_alternates`
to identify the requested scope. Only the supported book and
market inputs are eligible for the desk. [Coverage limits](broad-coverage.md)

Final-hour games are ordered by their due times. Within the working
allocation, the next game can use the first available turn after settlement.
Discovery and working pages share one serial reader. Refusal before transport
for lock or storage contention preserves the original due time. The nullable
`sgo_request_trace.working_due_at` records the oldest deadline on a working
page. Older installations leave it unset and retain their earlier evidence.

An independent verification can run before a future scheduled turn only
when the slowest recent full verification plus handoff time fits. A cold
reader protects overlapping scheduled work until it has a successful sample.
The reader checks again under lock and after reservation. Already due work,
paid ownership, the last protected study credit and the original deadline
remain binding. Historical costs can underestimate a new slow response.
Always report overruns and timing gaps separately.

## Minute-poll measurement

This is a diagnostic from the earlier minute-polling worker. Use
[the current scheduler](monitor-live.md#controls-and-scheduling) for expected
refresh timing. A retained study measures price-image changes for its sampled
window.

After successful full-alternate page admission, that worker recorded compact
quote-image and source-clock fingerprints for pregame events inside the final
30 minutes. Main-only fallback responses are excluded so a scope change cannot
masquerade as a changed price image. The
separate `.local/predict-odds/diagnostics/sgo-refresh-study.sqlite3` contains no
credentials, raw prices or financial accounting. It retains at most 10,000
samples and seven days. Restart loads the retained summary; a study error does
not fail acquisition or revoke committed prices.

The study summary reports: comparable polls, changed
quote images, clock-only changes, fully repeated polls, observed time gaps and
changed images observed earlier than a three-minute replay. A quote image covers
prices, lines and availability; a first sample is a baseline. The replay measures
earlier information, not order executions. Inspect the durable report without
issuing provider requests:

```sh
.venv/bin/python -m app.collection.sportsgameodds_study
```

Run the report where the retained study database is available. A local snapshot
app does not collect samples.

The Dashboard keeps each accepted exact side through its next refresh. The
inspector shows the latest successful check and the sportsbook's price-change
clock. An unchanged exact side advances the check clock. An omitted side keeps
its last accepted value, and an explicit withdrawal or newer main line changes
the corresponding market state. Same-book fair odds require matching opposing
sides. Experiment cutoff capture uses its own receipt and source-clock policy.
Vendor fair odds and book consensus have separate meanings from Predict's estimate.
[Calculation basis](benchmark-ev.md)

## Interrupted admission and retained prices

Original HTTP responses have a separate limit of 16,384 manifest entries and
128 MiB of compressed bodies. The free-disk floor also applies. Retention counts
time- and scope-specific receipts even when their bodies share a content hash.
Inspect the exact Data odds pull for its accepted receipt and original-body availability.
When original retention is refused, ordinary prices can still be admitted.
A batched T−10 capture requires its exact retained response. Increasing
headroom allows future retention and preserves the historical gaps and files.

A PostgreSQL timeout rolls back the whole page admission. The running collector
can retry the same settled page once while Stop and pause checks still allow
it. The retry preserves the original receipt and does not issue a second
provider request. A retry that times out leaves the source status visible and
collection follows its normal retry schedule. Restart does not guarantee replay
of a settled page that never reached storage.

An exact venue closure withdraws the current quote. The later closure receipt
can prevent an older replay from restoring it while keeping the original price
and clocks inspectable. A cancellation, suspension, or final status withdraws
the occurrence. Reopening requires a later nonterminal status with a fresh
price timestamped after the closure was observed. Each offer must clear that
same cutoff before it can return to the desk.

The working history has age and space limits. Pinned
evidence and saved odds use their separate retention rules. Switching the
aggregate provider withdraws the old provider's current authority while its
retained evidence remains accessible. [Storage ownership](storage-ownership.md) ·
[Runtime controls](data-app-runtime-contract.md#lifecycle-and-controls)

## Review account use and missed checks

Run the January 5 and January 10, 2027 reviews in Eastern time. Use the
same definitions for each, including the ledger's actual reset when known.
Keep the initial report and compare the second interval with the January 5
projection. These are owner reviews only. Leave issue #204 open through
both dated comments.

From the checkout, use a consistent SQLite backup or the existing ledger
with read access. Use a trusted PostgreSQL reporting connection separately.
Replace the dates and busy-game assumption with the review interval and
scheduled demand. Match the end of the SQL interval to the JSON `as_of`.

```sh
python -m scripts.sgo_budget_report "$LEDGER" --since 2027-01-01T00:00:00-05:00 --busy-games 75
psql -X -v ON_ERROR_STOP=1 -v since=2027-01-01T00:00:00-05:00 \
  -v until=2027-01-05T12:00:00-05:00 -f scripts/sgo_verification_usage.sql
```

The Python report opens SQLite read-only and makes no network requests.
Compare its last observed meter and observation time with fresh provider
evidence. Check account name, actual plan, reset, interval restrictions and
pricing directly with the provider. Check active experiment protections,
source pauses and Stop at the same time. The reported upper bound is before
those protections. It cannot authorize a request. The worker separately
protects the current checkpoint and one ordinary page before study admission.
Unresolved and interrupted objects stay exposed. A post-meter request can
explain a positive reconciliation difference. Review unexplained differences
without editing holds.

Charged objects are settled costs. Requests count dispatched event pages,
including failed responses. Meter reads use rate slots. Pre-dispatch refusals
and unknown outcomes are separate. Retry attribution requires a parent
attempt. Shared requests count once. The league breakdown uses settled
object attribution, including multiple leagues on one page. Operating days
use reservation time in Eastern time. For scheduled pages with a captured
deadline, compare actual HTTP start against the oldest due event on the
page. Legacy rows lack this timing. The SQL report counts committed
opportunities, including multiple members of the same request. Separate
observed provider refusals from local safeguards, contention and unverified
outcomes. Report missing coverage when no study is active. Never infer
profit or a positive verification from an unavailable check.

The typical projection extrapolates the sampled charges including downtime.
Busy demand replaces ordinary refreshes with 22 hourly and 20 final-hour
turns per full-day game plus the observed pace of the other lanes. Report
the assumptions, known schedule, sample gaps and reset basis alongside
shortfall and time to exhaustion. Compare with verified settlement data
and open exposure only if live trading is independently active. Quote
verified incremental cost and break-even net benefit before recommending
more capacity. This report makes no spending or trading change.
