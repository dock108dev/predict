# SportsGameOdds operations

SportsGameOdds is a selectable aggregate collector. It supplies attributed
exchange prices and sportsbook observations alongside the independent Kalshi
and Polymarket US native streams. The example configuration selects it with
acquisition off. Follow the [configuration guide](configuration.md#source-configuration)
for credentials and opt-in.

## Collection and budget

**Admin → Sources** shows scheduled collection and provider status.
**Admin → Spending** shows object allowance, reserves, charges, and outstanding
requests. Use the provider-reported usage and account limits. Keep SportsGameOdds
and The Odds API ledgers separate.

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

Local controls include a 10% account reserve and rolling operating ceilings
of 300 objects per 15 minutes and 16,800 per day. Pending T−10 work reserves
headroom ahead of other requests. The Dashboard refreshes due games inside two
hours one at a time, including alternates. Farther games in its 24-hour window
can receive batched main-line refreshes when a current venue price needs a
sportsbook reference. These targeted reads follow a 15-minute cadence based
on accepted checks and leave turns for scheduled discovery. Source status
reports deferred, failed, or partial refreshes separately from the line state.
The Dashboard and Experiments show sportsbook evidence and account constraints
separately from native venue availability. A retry clock is shown when the
applicable guard supplies one.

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
object charge. Admin reports `sgo_discovery_league_mismatch`, and the worker
keeps the last valid cursor for the next scheduled attempt. A rejected cursor
restarts the affected traversal. Exact event-ID refresh can span leagues.
Restart seeding applies phase, kickoff and terminal status before the schedule
limit. The truncation flag reports whether more eligible retained events exist.
Event refresh and discovery share the object budget. Near-start refresh can
request alternate lines for one event at a time. Only the supported book and
market inputs are eligible for the desk. [Coverage limits](broad-coverage.md)

Scheduling replans every minute, with separate wakeups for exact refresh and
time-band deadlines. This does not start another discovery walk or make a request
when no game is due. Games inside the 24-hour pregame window take priority
between discovery pages. Discovery retains its cursor and budget guards.

The planner forecasts the next 24 hours through each game's time bands, ending
pregame polling at kickoff. The target policy is one hour inside
24 hours, then one minute inside the final 30 minutes. The minute cadence is measured for information gain; provider prices may
change less often than polling.
It slows distant repeats first. If the requested schedule cannot fit, it slows
early repeat polls before stretching the late cadence in 30-second steps;
`budget_stretched` distinguishes that selected schedule from the requested one.
Active games are conservatively costed for the full horizon; a finish is never
invented. Planned discovery plus refresh stays within 90% where the slate fits;
the ledger still checks actual rolling expenditure before every request. Admin's
`schedule_budget` records the projection basis, requested and selected intervals,
advertised feed frequency,
discovery cost and headroom. These are targets, not source-latency guarantees.
[Provider plan frequencies](https://sportsgameodds.com/pricing)

## Minute-poll measurement

After successful full-alternate page admission, the collector records compact
quote-image and source-clock fingerprints for pregame events inside the final
30 minutes. Main-only fallback responses are excluded so a scope change cannot
masquerade as a changed price image. The
separate `.local/predict-odds/diagnostics/sgo-refresh-study.sqlite3` contains no
credentials, raw prices or financial accounting. It retains at most 10,000
samples and seven days. Restart loads the retained summary; a study error does
not fail acquisition or revoke committed prices.

Admin's source metrics include `late_pregame_study`: comparable polls, changed
quote images, clock-only changes, fully repeated polls, observed time gaps and
changed images observed earlier than a three-minute replay. A quote image covers
prices, lines and availability; a first sample is a baseline. The replay measures
earlier information, not order executions. Inspect the durable report without
issuing provider requests:

```sh
.venv/bin/python -m app.collection.sportsgameodds_study
```

For server measurements, run that module in the collector container. A local
snapshot app does not collect minute-poll samples.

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
The Research status reports the active bounds, usage, and accumulated gaps.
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
