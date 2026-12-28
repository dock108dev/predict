# Development

Run commands from the repository root. Python 3.14 and Node 24 match primary
CI. The package supports Python 3.11 and later. Some native sources use macOS
Keychain. On a machine with nvm, run `nvm use` to select the version in `.nvmrc`.

## Engineering handoff

Start with the active issue, its PR and the [release readback](CI.md#release-readback).
Keep current decisions, evidence and remaining actions on the issue and PR.
Recheck time-sensitive facts against the running application. Include the
observation time and time zone for any operating result.

For each open outcome record the responsible discipline, dependency, next
action, completion check and evidence pointer. Check current issue and PR
states independently of deployment. A closed issue may still have an
unmeasured operating target. Identify who can resolve each gap. Cite the
owner decision or repository rule behind an actual approval requirement.
Routine investigation and verification stay with engineering.

For a running study, compare the selected run in Experiments with the
current campaign, retirement and activation records. For Novig use the
authenticated read of `/api/research/workspace/novig-week` without a
historical selection and compare its baseline `id` with
`paper_automation.campaign_id` from `/api/research/workspace/execution`.
If either source is missing or the IDs disagree, record the gap and
verify the current run before attributing any activity. Report study
state, Paper control and Live authorization separately. Record the start
and effective cutoff in UTC and the study's named local zone. The earlier
of expiry and retirement governs. Recheck on or after the cutoff, on a
Stop or if identifiers differ. Never extend a prior run's active state
or pool its results with a replacement. Preserve unresolved exposure.
Study timing does not govern Dashboard publication.

Keep the procedure and synthetic examples in Git. Keep live identifiers,
private observations, exports and raw logs local. In public review notes
link the issue, PR and CI run and summarize verified behavior and limits.
Review `git diff --cached` before publishing. Leave unrelated engineering
queue edits with their owner.

### Checking simultaneous games

Run `python -m scripts.main_coverage --checks 6` in a configured read-only
database session during overlapping purchase windows. Each check reads the
current Dashboard membership, classifies lines and applies the paper clock
before counting prices. It never requests data or admits a purchase.
Checks are ten seconds apart plus read time. Count unique sides within
each game, venue and role. A change of role can put a side in both groups.
The lowest fresh share uses eligible readings, including repeats. Unknown
roles, interrupted images and empty checks stay visible outside that ratio.
Compare against retained decisions for the same interval. This cannot
recover missed ticks, infer commit time or establish missed profits.

The [budget report](../scripts/sgo_budget_report.py) separates scheduled
hourly and final-hour dispatch delay from transport duration. Older scheduled
requests without a recorded window remain unknown. Compare independent
checks separately. A response still needs usable exact prices in both readers.

## Install tools

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements-ci.txt
.venv/bin/python scripts/ci/validate_lock.py
.venv/bin/python -m pip install --no-deps --no-build-isolation -e '.[stream]'
.venv/bin/python -m pip check
```

The CI lock includes runtime, stream, test and build dependencies. Hosted
jobs install these same hashed requirements with pinned uv. Both local pip
and hosted uv validate the locks before the editable install. The
[README](../README.md) uses a smaller installation for ordinary operation.
Install both locks to run browser tests. On Ubuntu 24.04, install Chromium with
`--with-deps` to match the extended browser job.

```sh
.venv/bin/python -m pip install --require-hashes -r requirements-ci.txt -r requirements-browser.txt
.venv/bin/python -m playwright install chromium
```

For the focused release checks, install the checksum-pinned workflow and secret
validators on Apple Silicon macOS or x86-64 Linux.

```sh
.venv/bin/python scripts/ci/install_tools.py
```

## Ordinary app and background data

Follow the [README quickstart](../README.md#requirements-and-quickstart) to
start the web app without starting a collector. Use `--role app` or
`--role data` with the launcher to manage each process independently.
Stopping the web app leaves collection and shared calculations running.
Open Markets at `/`, Games at `/games`, Experiments at `/experiments` and
Admin at `/admin`. Existing exact `/data` links continue to resolve. General
score bookmarks open Experiments; Watchlist bookmarks open Markets. Legacy
Settings links open Admin operations, retaining their section fragments. Admin
starts with Collection, Novig Paper, and recent issues. Investigation tools open
quote tracing, collection diagnostics, and the bounded read-only database browser.
A successful Stop confirms collector cleanup.
Restarting either role preserves explicit pauses and accounting holds.
[Operation](configuration.md#start-and-stop) ·
[Runtime contract](data-app-runtime-contract.md)

The ordinary database launcher selects tools for the existing cluster's
`PG_VERSION`. Set `PREDICT_PG_BIN` to a matching installation if needed.
A cluster major upgrade requires a data migration. Test scripts create their own
clusters.

## Verified paper trading

### Main-first paper experiment

With migration 169 installed, choose **Experiments → Review main-first**.
During another run this is a read-only preview. **Start main-first experiment**
requires a separate owner decision. Deployment leaves every run in place.
This policy never submits orders. **Stop paper experiment** prevents new
purchases. Existing fills can still receive grades and corrections.

- The Dashboard discovers exact displayed dollars at the best ask from $1.
  A four-contract ask at 25 cents qualifies. A 3.99-contract ask does not.
  The separate $25 model, explicit previews and historical calculations keep
  their own sizing. Upcoming can show inventory with unavailable pricing.
- The [sampler](../app/storage/main_sampler.py) reads the current game
  across venues in a single database snapshot. It receives raw books after
  [Dashboard alternate selection](configuration.md#dashboard-alternate-odds)
  and computes its own after-fee values. Ordinary exchange and
  sportsbook inputs must still be valid when time windows open. At the
  earlier known start, count back 60 minutes for mains, 30 for alternates
  and 5 for the exclusive purchase cutoff. Observe the final 24 hours.
- Model the largest legal position costing at most $10 after fees. Require
  all of it at the ask, then at that price or better on the independent
  checks. Enforce win divided by risk from 1/3 through 3 before display
  rounding. Use the existing rounded 3.00% threshold. There is no extra
  daily or concurrent paper cap. Collection and credit controls still apply.
- Freeze the selected book's reciprocal main and normalized exact line.
  Verify contenders within the original five-second limit. Choose highest
  verified net EV among mains. Otherwise choose nearest to main per market,
  then higher EV. Across market winners prefer fair probability closest to
  half, then higher EV and stable offer ID. Missing checks that could change
  the winner prevent execution. A separate book check has at most five
  seconds, subject to earlier expiry and the same game cutoff.
- The [decision ledger](../app/storage/main_decisions.py) protects one fill
  per run and game. A resolved failure requires new economics and a ten-second
  cooldown spanning both five-second checks. Skip unchanged failed terms.
  The [storage limits](main-storage.md) also bound attempts and comparisons.

Use **Game decisions** to distinguish sampled opportunities from checks and
fills. **Export study ZIP** saves one unfiltered CSV and its matching context
in a single read. Follow [offline replay](sportsbook-close.md) on the extracted
pair. Use the same decisive grades for actual and expected dollars. Peak risk
uses retained grade clocks, so corrections can change its reconstruction.
Partial windows and unverified alternatives cannot establish missed profits.

### Legacy first-full policy

Experiments offers **Review paper trading** when no availability run is active.
Starting requires owner confirmation. Deployment creates an empty ledger and
never starts a run. The Dashboard works without either experiment.

1. The first full-size quote for an exchange, game, period, market, side and
   exact line reserves that attempt inside the publication transaction.
   Partial and repeated quotes stay visible without another verification.
   Failure, expiry or a restart cannot give the same selection a second chance.
2. Both independent price checks must pass within five seconds. The after-fee
   expected value (EV) decision rounds half up to two percentage decimals.
   For example, 2.995% passes and 2.9949% falls short. Cashflows stay exact.
3. After the saved decision, the same guarded exchange reader requests a new
   book and corroborates the market. Starting with that book, Predict models
   the smallest supported quantity to win $25 net at the original price or
   better. It applies the same EV test with the verified sportsbook probability.
   The execution result has at most five additional seconds and must precede
   the original expiry, kickoff and book expiry. A 27¢ limit and a new 28¢
   ask produce an unfilled attempt even when both earlier checks passed.
4. Each filled game can add up to five shared SportsGameOdds score requests
   under the ordinary limits. Stop ends new requests for this run. Matching
   scores from ordinary collection can still settle or correct a result.
   A missing score never implies a loss. Only matching decisive grades enter
   both expected and actual return. The denominator is total modeled cost
   including fees for those same fills.

The fill rate includes failed and outstanding first attempts. Distinct lines
and exchanges can share game risk. This is a visible-depth simulation and
cannot establish queue priority, actual execution, or provider settlement.
Open a paper run in Experiments to see **Active trades**, including pending
and unresolved purchases after Stop. Each row shows the simulated average
price and after-fee EV at execution. Expand it for detection and verification
values, then use **Inspect evidence** for the retained checks and grade.
Filter by exchange or search for a game, then export the matching trades
across pages. The observation cutoff stays fixed on export. A new grade
or correction can change the trade's status before download.

**Settled trades** shows the matching score, outcome and modeled return.
**Performance** compares realized and expected profit in fill order on the
same wins and losses. **Opportunities** retains observation history, failed
attempts and CSV. **Diagnostics** shows one result per first attempt. Select
an outcome to inspect its observations and export all matching rows. The
headline keeps every first attempt through the selected observation cutoff,
including open and incomplete attempts. Skips and missing attempt records
stay separate.

The CSV keeps the original paper status, primary reason and both independent
checks. The additional `paper_outcome` explains what the evidence establishes.
A timely, definitive exchange price or size rejection rules out a purchase
even if the sportsbook check failed. Truncated depth alone cannot establish a
shortage. Both checks can pass before EV falls below 3%. Conclusive verification
includes economic rejections and verified opportunities. The execution rate
uses all verified opportunities, including any still waiting for a new book.
Reasons for failed checks can overlap.

**Breakdowns** groups the same filtered population by exchange, game, date,
line type and other factors. `paper_date` is the Eastern date when Predict
saved the quote. A purchase after midnight stays with the original attempt
for conversion rates and counts on the new date for daily purchase volume.
Boundary days may be partial. Check Coverage for interruptions before
interpreting a zero.

Reproduce the workflow with the disposable SQL harness and these modules.

- `integration_tests/test_verified_paper.py`
- `integration_tests/test_verified_settlement.py`
- `browser_tests/test_availability_study.py`

### Returning to a live view

Ranked EV rechecks the published board when the page becomes visible,
connectivity returns or a suspended page resumes. During a recheck the
last displayed market is still from the previous read. A matching unchanged
response confirms that version. The exchange receipt age and the board
check time answer different questions.

Active trades, Settled trades and Performance read the selected paper run
again on return. While visible they also check one minute after each
completed read. This cadence limits repeat work on a report covering the
whole run. It does not bound provider or grading latency. A grade or
correction can change without a new observation ID. A failed read keeps
the previous results and their read time visible. A pending owner command
takes precedence over automatic reads. If its outcome is unclear, use
Refresh to read the saved run state.

An explicit `through` value pins the observation list, including on
later pages. Refresh returns to the current first page with the same
selection. Grading remains independent of the observation cutoff. A new
download can include later grade corrections.

### Reading purchase coverage

Only sample times inside a purchase window contribute to its peak counts.
During the first half hour of a game’s window, only identified mains count.
Show waiting alternates and unresolved line types separately. An unresolved
role prevents a sample from proving that no main qualified. From 30 to 5
minutes before start, both roles are open. Stale means an expired exchange
book. Report missing sportsbook evidence and other gaps separately.
Earlier summaries without complete role counts retain their original totals.
The change applies from the first new sample, including within a running study.

Kalshi and Polymarket US can publish separate batches concurrently during
open windows. Each venue locks its own offers in order. Both share the
publication lock, so a paid sportsbook update or maintenance still has
exclusive access. Limited storage headroom or a legacy study sends the same
receipt back through exclusive admission. This never refreshes its timestamp.
SGO ladders use the response byte limit and per-entry validation. A valid
101st alternate belongs to the same event and the same object charge.

## Frozen replay

Open saved capture and quote bookmarks in Data. For a dated paper run, use
Experiments to save a definition, replay retained inputs, inspect
published results or export frozen evidence. Saved offers preserve recorded
prices, fee terms and before-fee payouts. Missing archives remain unavailable.
Synthetic replay fixtures belong to development tests.
[Workspace guide](personal-data-workspace.md) · [Calculation basis](benchmark-ev.md)

## Interface review

Follow the [Predict design system](../DESIGN.md). For an app-wide pass, run the
[Predict interface audit prompt](#predict-interface-audit-prompt).

- Start with the decision each screen supports. On Markets, make the bet,
  venue, posted odds, effective odds, fair odds and selected book, net EV,
  observed size and quote age easy to scan. Use plain
  action labels and remove copy that repeats a heading or control.
- Give stale or saved prices, unavailable calculations, fee assumptions,
  collection problems, and empty results clear text. Keep recovery actions and
  quote or receipt times reachable where they explain a price or its absence.
  Tie badges, color, and animation to a real state or interaction.
- Reuse the workspace's typography, colors, controls, and spacing. Use
  headings and dividers for structure. Give distinct tasks and evidence their
  own panels when that makes them easier to find.
- Check the normal flow at phone and desktop widths. Exercise any loading,
  empty, saved, or error state the change touches and confirm that the primary
  action and supporting evidence remain reachable.

Adapted from [LLM UI Smells](https://gist.github.com/birep/bb865b2799d3f86d55fde62d7911afbb).

## Predict interface audit prompt

Audit the running Predict app, implement the supported findings, and
verify the changes locally on `main` in the existing checkout. Apply the
principles in [LLM UI Smells](https://gist.github.com/birep/bb865b2799d3f86d55fde62d7911afbb)
to decisions the owner makes in the app.

1. Read the applicable `AGENTS.md`, repository skills available to the
   session, the [workspace guide](personal-data-workspace.md), and the
   [focused checks](#focused-checks). Check the current tracker
   (`docs/engineering/phase2-20261122/queue.md`), Git diff, served revision,
   and available data before drawing conclusions.
2. Use the app at phone and desktop widths. On Dashboard, scan for a price
   and open offer details. Check sizing, Verify and the original export. Close
   details and confirm only the board keeps refreshing. Repeat with zero studies
   and a due task for a different game. In Games, find an upcoming game, change filters,
   and reopen exact quote evidence and contextual price history. In Experiments, open a paper trade
   and its audit or T−10 trail. In Admin, inspect collection status,
   the distinct collection and Paper controls, and Preferences. Fill gaps in local data with the repo's
   disposable fixtures and identify fixture observations in the handoff.
3. For each issue, record the screen, state, observed behavior, and what it
   costs the user. Check whether labels, containers, color, animation, and
   icons communicate information or support an action. Look for repeated
   headings, internal jargon, and status cues unsupported by evidence.
   Prioritize misleading states, blocked actions, and buried primary results.
   Keep price, time, source, size, fees, and collection limits legible.
4. Implement the evidenced fixes with existing components and tokens. Keep
   collection controls, saved evidence, and user data intact. Update the guide
   when it describes a different journey from the one the app supports.
5. Reopen the changed journeys and verify affected populated, empty, loading,
   delayed, and failure states. Run the relevant existing browser and
   repository checks. Finish supported fixes before the handoff. Report the
   concrete before and after, the checks and results, and any limits of the
   local evidence.

## Focused checks

Start with `.venv/bin/python scripts/ci/affected.py --plan` to see the complete
working-change plan and its routing/fallback reasons. Omit `--plan` to execute,
or use `--full` for all registered behavior lanes. For the focused personal
release checks, use `.venv/bin/python scripts/ci/fast_checks.py --plan` and omit
`--plan` to execute the local checks. Add `--paths` followed by sample changed
paths when checking routing. The local selector commands execute validation with
fixtures. Push and deployment use the hosted release workflow.
[CI checks and local reproduction](CI.md#local-reproduction)

Choose the checks that exercise the changed behavior. CI's portable manifest
and disposable database harness separate ordinary tests from historical tools
that require local evidence. Avoid running SQL tests directly against the
ordinary project database.

```sh
.venv/bin/python -m ruff check app tests scripts/ci browser_tests
.venv/bin/python -m ruff format --check scripts/ci browser_tests tests/test_ci_*.py tests/ci_support.py
.venv/bin/python scripts/ci/validate_contract.py
.venv/bin/python scripts/ci/docs.py
.venv/bin/python -m pytest -q tests/test_ev09_asset_delivery.py
git diff --check
```

| Change | Focused tests |
| --- | --- |
| Workbench campaign save, retained replay, grading and export | `browser_tests/test_paper_campaign_integration.py` through the disposable SQL harness |
| Workbench dated offers export and its digest | `tests/test_research_offer_export_api.py` |
| Data markets, filters, grouping and exact offer evidence | `browser_tests/test_personal_data_workspace.py`, `tests/test_data_workspace_sql.py` |
| Current PostgreSQL admission, game grouping, arb expiry and recovery | `tests/test_current_pregame_sql.py`, `tests/test_pregame_board_views_sql.py`, `tests/test_fee_pricing_sql.py` |
| Private local snapshot transfer and target guards | `tests/test_dev_snapshot.py` |
| Retained desk rendering and selection | `tests/test_f07_desk_ui.cjs`, `browser_tests/test_ranked_desk_journey.py` |
| Snapshot math and evidence | `tests/test_snapshot_display.py`, `tests/test_snapshot_benchmark.py`, `tests/test_comparison_snapshot_sql.py` |
| Source lifecycle and Stop | `tests/test_current_service.py`, `tests/test_data_runtime_unit.py` |
| SportsGameOdds admission, reference retention and Monitor recovery | `tests/test_sportsgameodds_ingress_sql.py`, `tests/test_sportsgameodds_reference_sql.py`, `tests/test_pregame_cohorts_sql.py` |
| Scanner policy, settlement, and fees | `tests/test_scanner_kalshi.py`, `tests/test_scanner_polymarket.py`, `tests/test_scanner_native.py` |
| Failure handling and launcher security | `tests/test_abend_handling.py`, `tests/test_security_hardening.py`, `tests/test_dashboard_security.py` |

For fixture-generating Node tests, set `PYTHON="$PWD/.venv/bin/python"` if
your test interpreter differs. The portable runner sets it itself.

The SQL harness creates and tears down a disposable socket-only PostgreSQL 16
cluster. Run it as an ordinary user. If needed, set `PG_CONFIG` or pass
`--pg-config /path/to/postgresql@16/bin/pg_config` to select tools.
Select specific modules with `--tests`. Use a fresh report directory for
each run.

```sh
.venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" \
  --tests browser_tests/test_paper_campaign_integration.py
```

For all registered SQL targets, use the same [four shards](engineering/actions-performance.md)
as Full validation. This keeps incompatible fixtures apart and gives each
process its own 900-second limit. The local `affected.py --full` command also
runs these shards, plus the other behavior lanes.

```sh
(
  set -e
  reports=$(mktemp -d)
  echo "$reports"
  for shard in 1 2 3 4; do
    .venv/bin/python scripts/ci/postgres.py --report-dir "$reports/$shard" \
      --shard-count 4 --shard-index "$shard"
  done
)
```

Use `--da-separation` when checking app and collector isolation, per-game
result reuse, or publication while financial results are unavailable.
Fixtures make zero provider requests.

## SportsGameOdds system replay

Install PostgreSQL 16, the locked Chromium from the browser requirements, and
Caddy. Set `PG_CONFIG` for the disposable SQL harness and `CADDY_BIN` if
Caddy is outside your path. Run the process-level smoke from the checkout.

```sh
.venv/bin/python scripts/ci/postgres.py --report-dir test-results/system-replay --tests browser_tests/test_system_replay.py::test_sgo_source_to_screen
```

Use an empty report directory. The replay drives the same exact offer
through SportsGameOdds events and usage fixtures, the collector, PostgreSQL
16, and signed-in Chromium. It records SQL and visible evidence for a reprice
and withdrawal, verifies web replacement with the collector running, and
checks the saved Original. The only provider traffic goes to the fixture.

Run the two ordinary and two busy-slate repetitions from fresh disposable
state with the same browser view and source turns.

```sh
.venv/bin/python scripts/ci/system_benchmark.py --report-dir test-results/system-benchmark
```

The benchmark retains the runner and workload, per-receipt stage timings,
viewport observations, and a summary. The 3–5-second typical and 10-second
p95 receipt-to-visibility reference is advisory. Four short replays expose
writer delay and tell you how much these runs varied. They cannot estimate a
hosted tail percentile.

### Markets delivery under concurrent writes

Run the following from this checkout with the same disposable PostgreSQL
setup. The optional large sweep waits through the actual storage retry.
It uses synthetic transport and makes no paid requests.

```sh
.venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" \
  --tests tests/test_novig_independent_publication_sql.py \
  tests/test_sgo_delivery_sql.py browser_tests/test_sgo_dashboard_delivery.py
PREDICT_SGO_BUSY_SWEEP=1 .venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" \
  --tests tests/test_sgo_monitor_admission_sql.py::SgoMonitorAdmissionSQL::test_manual_full_slate_with_existing_quotes_and_native_heads
```

- Compare each accepted market, side, sequence and immutable revision with
  the first visible price **and** quantity. Count missing, superseded, clipped,
  expired and withdrawn rows separately. A ready notification proves no paint.
  Measure Novig delivery under three seconds and before the original action
  deadline separately. A missed delivery target still requires publication of
  a valid observation. Check changed references under five seconds using the
  actual input revisions.
- `sgo-full-slate.json` separates 63-game admission through final SQL from
  subsequent valuation work. The ordinary fixture advances its retry clock.
  Only a comparable funded sweep can qualify the 25-second operating target.
  Compare `queue_age_ms` (oldest eligible obligation in the selected game)
  with `generation_age_ms` (latest receipt). Parked venues remain pending.
- Use the worktable version, scope, current availability and ETag together
  when continuing a page. Apply exact removals before grouping or ranking.
  Discard cached authority after lost notifications or overflow until SQL
  confirms each affected offer. Saved pages cannot restore executable Novig
  prices. Keep prior checked and acted-on revisions available as history.

For [Novig comparison and execution](architecture.md#novig-comparison-and-execution),
run the independent pricing oracle and worktable order checks. In disposable
PostgreSQL, cross the real cache-adjusted deadline with no experiments,
change only the sportsbook pair, then change the venue. Check history and
Paper rejection. The browser cases hold an open tab across a 304 and test
separate purchase and net-win amounts at desktop and phone widths.

```sh
.venv/bin/python -m pytest tests/test_f13_pricing.py tests/test_prepared_views.py
node tests/test_dashboard_eligibility.mjs
.venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" \
  --tests integration_tests/test_f13_*.py browser_tests/test_dashboard_win_target.py \
  browser_tests/test_sgo_dashboard_delivery.py
```

For the built-role rehearsal, build the Dockerfile's `web`, `collector`
and `archive` targets and set `PREDICT_WEB_IMAGE`, `PREDICT_COLLECTOR_IMAGE`
and `PREDICT_ARCHIVE_IMAGE` to those local tags.

```sh
PREDICT_REPLAY_PYTHON="$PWD/.venv/bin/python" PREDICT_CI_REPORT_ROOT=test-results/compose-rehearsal bash deploy/smoke.sh
```

The rehearsal adds a fixture provider and a loopback Caddy entry to the
disposable Compose project. The web and collector run code from the built
images. It keeps the existing database role and rollback checks and runs
the same Chromium case in a fresh Compose project. See [CI and release](CI.md).

## Extended checks

The PR and manual Full validation workflow uses Ubuntu 24.04, Python 3.14, Node 24,
Poppler, Chromium and PostgreSQL 16. Run the descriptor-relative security
regression on Linux. It skips on macOS. Use fresh output directories to preserve
results from earlier attempts.
[Extended workflow](CI.md#optional-extended-checks)

```sh
PATH="$PWD/.venv/bin:$PATH" sh scripts/check-ci --output "$(mktemp -d)"
.venv/bin/python -m pytest -q tests/test_ci_*.py
.venv/bin/python scripts/ci/package_smoke.py --report-dir "$(mktemp -d)"
```

The portable runner uses the registered Python and client suites. The package
smoke builds and installs a fresh wheel in a temporary directory outside the
checkout and loads the bundled November 23 audit input with database access and
decision application disabled for that loader check.

### Historical replay with retained inputs

Default pytest discovery starts in `tests/`, `browser_tests/` and
`integration_tests/`. Saved diagnostics under `test-results/` are outside the
default search. Database integration cases run through `scripts/ci/postgres.py`
and skip when invoked without its disposable cluster. Normal collection also excludes historical modules whose
fixtures live under the ignored `evidence/` directory. Pass a module by
filename to opt in, for example `.venv/bin/python -m pytest -q tests/test_public_page.py`.
Restore the corresponding retained evidence to its original paths first.

| Module under `tests/` | Required inputs under `evidence/` |
| --- | --- |
| `test_native_books.py` | `native-gap-derived-20260930-v1/captured-pages.json` and `native-books-20260930/run-spec.json` |
| `test_native_gap.py` | `native-probe-r2-derived-20260930-v1/captured-pages.json`, `native-gap-probe-20260930/run-spec.json` and `native-gap-preparation-20260930/participant-bindings.json` |
| `test_native_metadata_repair.py` | `native-nyi-tor-20260930-v1/run-spec.json` and the saved session under `native-nyi-tor-attempt-5c26ecaf-d41b-4589-a590-d2423e2aa62d/5da7cfc8-926c-4591-a6e9-e3354942d45b/` |
| `test_public_contracts.py` | The verified `public-contract-bindings-20260930-v1/` bundle and matching baseline inputs described below |
| `test_public_page.py` | `public-nfl-reference/vegasinsider.html` and `public-nfl-reference/capture.json` |
| `test_research_loop.py` | The same public page inputs and `multi-game/sessions/5c9b7dca-a813-4d77-80f5-0691d06068eb/` |

#### Public contract provenance

Restore the exact September 30 public contract bundle under
`evidence/public-contract-bindings-20260930-v1/`. Verify its original
`artifact-manifest.json` and the source digests in the
[public contract registry](../app/fixtures/public-contracts-v1.json).
The baseline provenance case reads every registry `sources` path, then
checks `baseline.json` against the named tracked files, the sealed source
package and these additional retained inputs under `evidence/`.

- `source-engineering-extension-20260930-v1/requirement-status.json`
- `source-engineering-extension-20260930-v1/external-blockers.json`
- `public-contract-integration-20261001-v1/verification/pre-repair-session_history.py`

The December 17 audit could not locate the verified bundle. The first missing
input for the baseline case was `public/us-fees.md`. The award identity case
requires `public/retained-award-records.json` from that same bundle. Both
historical provenance claims remain unverified for the audit candidate.
Use the exact retained bytes with the registry hashes when they become
available. Today's provider pages and newly assembled award records cannot
verify those historical claims.

```sh
.venv/bin/python -m pytest -q tests/test_public_contracts.py \
  -k 'all_public_sources_are_retained or retained_awards_without_literal_year'
```

## Synthetic preview

```sh
.venv/bin/python -m tests.current_integration_server --synthetic-test --port 8797
```

Open the printed loopback address. The injected provider makes no source
requests. Stop it with Ctrl-C. `/__test/commit` is a route on this test server.
Browser fixtures exercise presentation and API contracts, while disposable SQL
tests exercise persistence.

## Frontend sources

The authored frontend is under `app/dashboard/opportunity_static/current/`.

- Markets (`/`) uses `dashboard.html` and `dashboard.js`. Games (`/games`)
  and exact `/data` bookmarks use `data.html`, `data-workbench.js` and `data.js`.
- Experiments (`/experiments`) uses
  [experiment-workspace.html](../app/dashboard/opportunity_static/current/experiment-workspace.html)
  and [experiment-workspace.js](../app/dashboard/opportunity_static/current/experiment-workspace.js)
  for campaign forms, saved runs and paper results.
- Admin (`/admin`) uses `administration.html` and `administration.js`.
  Collection controls and Paper controls open `/admin?section=operations`
  at `#collection` and `#execution`. This page loads `settings.html`,
  `settings.js` and `execution-settings.js`. Use `/admin?section=calculations`
  for fee assumptions. Old `/settings` links redirect to operations.
  Hosted pages and redirects require the [owner session](hetzner.md#remembered-sessions).
- `workspace-nav.js` and `workbench-shell.css` provide shared navigation and
  layout. `app/dashboard/workspace_routes.py` owns the page mounts and legacy
  bookmark mapping.

The retained desk, pregame, journal, stored and Scanner modules still have
compatibility and fixture coverage. `pregame-math.js` owns its disclosures and
`pregame-ranking.js` remains generated. Retained desk pages load `desk.css` before
`desk-components.css` to preserve the cascade. The journal API owns recorded
fills and correction history. [Scanner API](scanner-client-contract.md) ·
[Journal](bet-journal.md)

After editing an authored input to the stored or Scanner bundles, regenerate
the tracked assets. The generator handles a closed set of named imports.
Edit the authored files and keep the generated files in sync.
The same command generates `pregame-ranking.js` from the pure catalog in
`app/storage/pregame_ranking.py`. Edit that Python owner for method metadata,
defaults and explanations; the dropdown and math disclosures import its generated
module. The command also emits `appearance-policy.js` from
`app/dashboard/appearance_policy.py`: edit that owner for starter palettes,
defaults, modes and preference validation patterns. `prism-theme.js` owns color
derivation and contrast; `prism.js` owns interaction and uses the generated
contract to validate browser cache and server responses. `--check` rejects
stale ranking/appearance metadata alongside stored/Scanner drift.

```sh
.venv/bin/python scripts/build_stored_frontend.py
.venv/bin/python scripts/build_stored_frontend.py --check
node --check app/dashboard/opportunity_static/current/stored.js
```

Reload frontend changes in the browser. Restart the affected app or collector
process after changing its backend code.

## Maintenance boundaries

[Architecture](architecture.md) describes module ownership. Preserve public
imports, packaged asset paths, protocol versions, and applied migration files.

For a missing ranked offer, start with [collector health](collector-health.md)
and trace the exact contract, reference revision and receipt. `NativeTrading`
owns exchange discovery and book selection. The SportsGameOdds worker admits
frames through `current_database.py`. Storage's `native_trading.py` pairs
eligible inputs and records the offer and snapshot. Use
`native_trading_dashboard.py` for current SQL projections, `dashboard_worktable.py`
for publication and `dashboard_snapshot.py` for page order, counts and expiry.
Inspect `research_api.py` and the current Dashboard modules for transport and
display. A missing study cannot explain a missing Dashboard offer.

For a settled trade start with the frozen attempt and its matched grade in
`verified_portfolio.py` and `availability_report.py`. Preserve the sealed v2
and v3 readers selected by `native_book_comparison.py`. Check
[affected tests](validation-selection.md) for the owner changed. Investigate
[shutdown](collector-shutdown.md) separately from [recovery](restore-rehearsal.md).

Keep database queries in `current_pregame_read.py` separate from calculation and
recovery writes in `current_pregame.py`. The public read facade preserves the
clock and route resolver. Local-selector tests live in `tests/test_ci_affected.py`;
CI environment guards and reporting tests have separate modules.
`test_ci_required_evidence.py` covers artifact and shard qualification
and rerun evidence. Run `.venv/bin/python scripts/ci/check_contracts.py`
to reproduce PR discovery, both selectors and evidence rejection. Journal browser
flows use `browser_tests/journal_fixture.py`, with manual edits/settlements in
`test_bet_journal.py` and observed-log/lazy-close flows in
`test_journal_opportunity_log.py`. Local journal selection includes both files.

Keep transaction and mutable-state ownership clear. The personal journal owns
entry identity, revisions and history in one transaction. Reported-fill
validation and frozen-price/fee derivation live in `bet_journal_trade.py`; callers
pass the journal clock explicitly. Measurements and source sampling remain
separate modules. The SGO worker owns event cursors,
in-flight pages, Stop handling and admission acknowledgement. Transport,
scheduling, accounting and measurement logic have separate owners.

The native book writer uses the confirmation owner's canonical seal. The
comparison read projection uses bounded gzip JSON. The reader also accepts
saved `PJ1` gzip projections and retained LZMA snapshots.

- Keep source Stop, synchronization, and socket shutdown in the transport
  lifecycle. Exact book persistence acknowledges the active generation before
  downstream publication. Catalog selection and diagnostic helpers live in
  `app/collection/current_native_catalog.py`.
- Keep authority checks and transaction boundaries with the publication
  owners. `ordinary_publication.py` owns capture, retries, sealing, and leases.
  `ordinary_dependencies.py` reads exact dependency witnesses.
  `ordinary_result.py` binds capture authority, fees, and payoff.
  `desk_sportsbooks.py` enriches exact desk lines without dispatching data.
- `desk_lines.py` resolves published main-line roles for Browse and the unit
  board. Retained comparisons use the same signed-line normalization with
  their existing coverage-based selection.
- Current reads use the read clock for pregame cutoff. Saved lists and details
  use each offer's capture clock, falling back to its result clock.
  Preserve source clocks and exact offer identities across list and detail reads.
- The desk list controller keeps ranking, filters, fetch cancellation, scroll,
  and Back state together so it can restore the exact loaded page. The drawer
  keeps leases, adoption, and cancellation under one selection lifecycle.
  Inspection retains its single-quote and pair renderers together where they
  share fee evidence, source clocks, state labels, and disclosure primitives.
- The compatibility `latest_board.py` coordinates retained publication and
  detached snapshot and slate reads. SQL fixtures cover restart and captured
  reads. Changes to targeted tests also need to update the SQL runner's selectors.
- The compatibility `stored-controller.js` owns polling, retained list state,
  and selection for the older reader. Its checks run separately from the
  current desk.
- `deploy/release.sh` keeps digest validation, migration checks, and rollback
  under one restricted-SSH rollout transaction.

The journal storage owner remains one class because identity lookup, revision
checks, correction receipts and history must share explicit SQLite transactions;
fill validation/derivation is the independent boundary extracted from it.
`bet_journal_metrics.py` retains exact entry/close/settlement analysis together:
those outputs share quote-eligibility clocks and cashflow completeness checks.
The controlled-clock activity tests retain their common Store/Worker state machine
so interleaving, final authority checks and held exposure use the same fake clock.
The remaining manual journal browser cases share editor/settlement controls;
opportunity-log flows now have their own module. Large modules still require a
cohesion review when their responsibility changes; line counts are maintenance
review triggers, not a target to reach by compressing code. Applied migrations,
generated assets, authored replay fixtures and sealed source ZIPs are retained.

Keep credentials, operator state, local task queues, reports and coding notes
out of Git. Lasting documentation describes software behavior and supported
workflows, not individual development runs.
Keep required fixtures in `tests/fixtures` or `app/fixtures`, and keep reusable
wire examples with their contracts. Preserve the packaged frontend assets and
the exact sources and guard receipts required by sealed tools. Each `SOURCE.zip`
under `scripts/v1_coverage_package` and `scripts/v1_counterpart_package` has an
exact digest in its seal and is used by offline tests or the package launcher.
The Markdown files in `tests/fixtures/comparison-oracles` are also checked by
digest. Their original links are part of the archived inputs.
To find paths already tracked despite ignore rules, run
`git ls-files -ci --exclude-standard`.

## Acquisition and publication

Use authored mixed-state fixtures and the disposable PostgreSQL lane for
census, cancellation, and current-row checks. The acquisition report reads
committed census data without fetching providers. A partial census or featured
query cannot establish full-provider coverage.
[Acquisition boundaries](acquisition.md)

## Raw reader

`raw_price_api.py` owns read snapshots and `raw_prices.py` reads acquisition
rows. Optional captured calculations have a separate owner. Exercise changed
reads through `tests/test_raw_prices_sql.py` in the disposable SQL harness.
[Raw prices and read lifecycle](raw-prices.md)
