# Private beta CI and deployment

Predict has one owner and one active working copy. Automated releases come from `main`. Staging uses a separate administrative handoff. Normal CI protects
data, calculations and the personal server. It does not qualify a public launch,
multiple users, onboarding, marketing or an enterprise release process.

[Workflow graph and decisions](engineering/actions-modernization.md) · [Execution parity](engineering/actions-parity.md) · [Timing study](engineering/actions-performance.md) · [Governance checks](engineering/actions-security.md)

## Check authority

| Checkpoint | Candidate and comparison | What the result establishes |
| --- | --- | --- |
| Local `affected.py` | Index, worktree and untracked paths plus optional merge base | Selected local behavior. `--plan` only previews commands. |
| [Full validation](../.github/workflows/full-validation.yml) on PRs to main | GitHub test merge with both parents verified | Source, discovery, security, package, clients, offline, Chromium, system replay and four PostgreSQL shards. `CI readiness` binds successful execution to the PR and tested tree. |
| [CI](../.github/workflows/ci.yml) on main push | Identical PR tree or fresh combined validation | Deployment verifies the qualification, prepares images and checks the proxy. Only a positive host receipt confirms installation. |
| [Image security](../.github/workflows/image-security.yml) | PRs touching image inputs or reporting, daily and manual main refresh | PRs compare changed supplier pins and show candidate runtime matches. Main refreshes high and critical alerts on published inputs without a deployment. |
| [Checked staging](../.github/workflows/staging.yml) | Staging push, every changed path since main and a compatible installed ancestor | Full plus focused release checks and clean role archives. A separate trusted launcher requires CodeQL and verifies the host before any replacement. |
| Manual Full validation | Dispatched SHA and run attempt | Standard suites with optional single-commit measurement. Cannot substitute for a PR run. |
| Manual CI on main | Current main against a confirmed installed ancestor | Defaults to validation only. Choose publication, ordinary deployment or guarded maintenance explicitly. |
| [Optional diagnostics](../.github/workflows/assurance.yml) manual dispatch | Dispatched SHA | Select health, audits, PostgreSQL, Compose, benchmarks or all. The [storage workflow](../.github/workflows/storage.yml) is reusable only. |

On December 31, 2026 UTC the [main ruleset](https://github.com/dock108dev/predict/rules/27599510)
required one approving review, dismissed stale approvals and required
`CI readiness` at merge. Check `gh api repos/dock108dev/predict/rules/branches/main`
for current rules. Release qualification is enforced in the workflow.
The current PR workflow requests read-only permissions and no deployment credentials.
The `hetzner` production environment allowed only branch `main`.
[Recheck both policies](engineering/actions-security.md) before relying on them.

## Checked staging

The [staging workflow](../.github/workflows/staging.yml) invokes the same Full
workflow on the exact pushed commit. In parallel it exercises the disposable proxy
and [focused selection](../scripts/ci/staging_checks.py) on the union of paths
touched since protected main. An intermediate release can have changes that
were reverted before this push. The complete path set covers those changes too.

The staging runner checks the proxy and runs the selected SQL targets outside
Full’s four registered shards. Selecting a whole module still runs it when
Full owns just two cases. The PR-specific SQL job remains separate on the final PR.

Full readiness independently computes the selection from Git history. It first
verifies the exact default collection, JUnit identities, optional skips, client
logs, generated assets, SQL tooling and signed-in replay. It then checks that
each shared selection has a required case in the correct lane. Missing cases,
wrong owners and earlier attempts fail staging. The [administrative launcher](../deploy/staging.py)
requires identical plans, an exact ordered list of successful additional
checks and evidence, the additional SQL case identities from Full discovery,
and the replay for this revision. Dropping a batch from
both lists cannot satisfy the independent plan. A failed staging attempt needs
a full rerun, including all 12 offline parts. The aggregate report and each
component must come from that attempt. Main and PR retry policy is unchanged.

Full and focused validation both gate a clean image build in a fresh runner.
The workflow has no package or deployment credentials. It retains three images
in one archive, their exact input fingerprints, image IDs, archive checksum
and source tree. A successful build alone cannot install anything.
Follow the [administrative procedure](hetzner.md#checked-staging-maintenance)
to verify GitHub's CodeQL workflow, the reports and the images.

### Where validation time goes

Before sharing results, [staging run 52216591724](https://github.com/dock108dev/predict/actions/runs/52216591724)
finished validation in 821 seconds. Full took 807 seconds from run creation.
The staging runner used another 818 seconds in parallel. Only 14 seconds
extended the observed validation path. Sharing proven overlap primarily saves
runner use. A fresh checkout, proxy, selection and any extra SQL still cost time.

Of 8,521 collected tests, Full reported 7,723 unique cases including two
permitted skips, plus 2,394 additional subtest counts. The other 798 were
673 deferred, 29 archival and 96 conditional SQL cases outside this selection.
The grouped browser reports also appear in an aggregate and count once.
The second runner really did execute another 3,498 case rows, with
366 additional subtest counts reported separately. All 2,656 portable, 675
SQL and 167 browser identities already appeared in Full. This included all
44 database-backed browser cases and the same optional captured-population
skip. The 61 Node commands and generated asset check also ran in Full.
This evidence applies to this push. Each new push recomputes its obligations.

In [PR 188](https://github.com/dock108dev/predict/actions/runs/52196917555), the
critical path was 3 seconds queued, 146 seconds for quality, 2 seconds waiting
for SQL, 672 seconds of supplemental SQL and 19 seconds through readiness.
The slowest registered SQL job took 602 seconds and the browser took 389 in
parallel. Total elapsed was 842 seconds, with about 91 runner-minutes.
A separate CodeQL result took 273 seconds. Build, installation and first fresh
receipts have their own clocks.

Quality checks packaging, security, test discovery and the failure handling of
the reports themselves. Discovery and reporting regressions now run concurrently
with independent pytest caches. The step joins both and validates the complete
collection even if either fails. The browser aggregate repeats the results of
its grouped components, so count only the components plus the separate SQL
journey. The historical 7,749 JUnit rows represented 7,747 distinct identities,
2,420 subtests and three skips. Two LatestBoardSQL cases ran in both lanes.
That overlap does not establish that focused and Full results are interchangeable.

The supplemental SQL tests exercise publication, cold launch and repair against
real PostgreSQL. LatestBoardSQL used about 401 seconds and PublicationRepairSQL
134. Removing this job would leave the 602-second storage lane and would lose
the extra SQL cases. A local replay fitted the four registered shards to the
87 measured PR targets. Its slowest summed case time fell from 567 to 508
seconds, but rose from 584 to 599 on the held-out
[maintenance run](https://github.com/dock108dev/predict/actions/runs/52199991191).
Keep the current weights. Refit only with stable timing evidence across runs.
These are replay estimates, excluding runner setup and queueing.

## PR to deployment

Full validation replaces the separate PR discovery workflow. New commits cancel
superseded PR runs. The quality artifact includes the default collection and
`affected.json`, a preview of local commands for the verified PR base and
test merge. The quality job publishes the preview. When it selects additional
SQL, the **Supplemental PR SQL** job starts alongside the four storage jobs,
browser and offline suites after quality passes. It reads the exact quality
artifact, re-creates the plan from the merge and writes its own
`ci-sql-<run>-<attempt>` artifact. Coverage (when requested) and readiness
both wait for this job. A partial rerun may reuse independently verified
successful job attempts. A failed or incomplete retry cannot use older results.
Readiness independently derives the expected targets and checks the report.
A successful empty plan differs from a missing report or a non-PR run.
To request coverage on the next PR event, include `[measure-coverage]` in
the PR body before opening or pushing. That event binds the choice for all
lanes. A requested measurement must pass before readiness. Only a PR gets
the `CI readiness` job name. Other Full runs report `Validation result`. The four registered SQL shards
always run after quality succeeds. When an edit requires additional focused SQL
targets outside those shards, [PR SQL](../scripts/ci/pr_sql.py) runs them in a
disposable cluster and checks their JUnit identities against the collection.

On a merge, the read-only [verifier](../scripts/ci/pr_validation.py) locates the
merged PR and the newest Full validation run for its head. If the run is still
in progress, the candidate job waits within its 60-minute timeout. It requires
the same repository, PR event, successful workflow and readiness job, matching
run and attempt, and passing evidence in every lane. Only JSON data is read
from the PR readiness archive. The tested Git commit must have the previous
main revision and PR head as parents. Its tree must match the pushed checkout.
This allows squash commits while rejecting a changed base or merge resolution.

A verified PR supplies a proof and skips focused test planning. GitHub can still
expand the environment of a skipped step. Use the planner's scalar step
outputs for conditional setup and receipt flags. Decoding the absent plan
there prevents even a verified merge from reaching image preparation.
Focused preflight still compares the complete selection and its plan ID to
the commands regenerated from the checkout. Preparation requires exactly one
of the PR proof and the focused selection before registry login.

If the latest valid PR run tested an older ancestor of the push base,
the verifier checks its original parents and tree but issues **no proof**.
The candidate runs focused checks against the installed release. The same
push must then pass [Full validation](../.github/workflows/full-validation.yml)
on its exact SHA before preparation. An empty PR lookup can mean either a direct
push or a merge that GitHub has not indexed yet. Both run the same extra
Full check. A failed or incomplete associated PR still blocks deployment.
Manual recovery uses the [explicit modes](hetzner.md#releases). A plain
manual CI dispatch on main runs focused checks, the disposable proxy and Full
without writing packages or requesting SSH. An unknown or explicitly broadened
comparison requires focused checks including supplemental SQL and Full before
publication. A manual Full run alone cannot supply release proof.

The [migration check](../scripts/ci/release_schema.py) runs independently of
test selection for enabled ordinary deployments, including verified merges.
It compares ordered SQL filenames and Git blob IDs against the last confirmed
installation across up to 30 completed main runs. An exact pre-rollout
`schema_pending` refusal leaves that baseline in place. A later push still
includes all migrations since the installation even if it changes only docs.

An append-only change reports **Maintenance required** and skips the entire
production job. Validation, publication and image advisories still run. A
successful maintenance receipt updates the baseline for subsequent pushes.
Missing, expired or conflicting installation evidence, incomplete trees and
rewritten migrations fail the check. Reconcile the [release record](#release-readback)
before recovery. This comparison predicts the need for maintenance. The host
still verifies the live migration ledger and checksums under its lock.

| Result | Next action |
| --- | --- |
| Superseded | Follow the newest main run. The runner checks main before validation, build and handoff. The host checks again under its deployment lock before replacement. |
| Validation failed | Inspect the latest readiness and test reports. Missing, failed, cancelled, expired, unrelated or inconsistent PR evidence cannot start a handoff. Correct the failure first. |
| Maintenance required | Schedule the [guarded maintenance procedure](hetzner.md#releases) with backup and migration. Never rerun ordinary deployment to force a schema change. |
| Schema unverified | Check database access and the installed ledger against the migration checksums. A failed read cannot establish a pending migration. |
| Staging owns the host | The staging guard refused main before rollout (`staging_active`). Reconcile the active study and follow the [guarded return to main](hetzner.md#returning-from-checked-staging-to-main) in an approved window. Retrying CI cannot transfer ownership. |
| Collection continuity unavailable | Leave the collector running. Check applied Compose, role settings and the collector digest. Check for a legacy collector needing the [one-time permit](hetzner.md#collector-image-maintenance), pending controls or active execution. |
| Installed | Read back the exact digests, migration checksums, worker heartbeat and source progress. A passing workflow alone cannot establish installation. |
| Handoff uncertain | Reconcile the host marker, rollback logs and running digests before any retry. |

A terminal pre-rollout refusal from the fast host handler with SSH exit 1
remains a failure. A lost connection, conflicting markers or late schema
change requires reconciliation even when an earlier line mentioned maintenance.
Only the exact deployment receipt confirms installation.

Do not cancel an active handoff. A push arriving after the last locked
freshness check can require a second installation. With collection enabled,
the [host guard](hetzner.md#bootstrap-the-v2-release-guard) keeps the
existing collector for unchanged inputs. Eligible collector image updates
use a [bounded drain and restart](hetzner.md#automatic-collector-image-updates).
The first installation on a legacy collector requires a
[one-time maintenance window](hetzner.md#collector-image-maintenance).
Verify continuing source progress
and fresh eligible comparisons separately. A stable container ID and start
time alone cannot establish uninterrupted coverage.

## Offline checks

For the optional cross-lane report, see [validation coverage](validation-coverage.md).

Full validation runs the entire offline inventory across twelve standard Linux
runners. [Recorded durations](../scripts/ci/offline_shards.py) distribute the
longer modules first. Each Python module still gets its own process. A new
module receives a default weight and runs automatically. Local `sh scripts/check-ci`
keeps the serial workflow.

The Offline checks job requires every part to succeed, verifies each part's
ordered inventory and revision, and combines the raw branch data before
generating coverage JSON and XML. CI readiness checks the combined JUnit
files, client logs and counts against the full catalog. On a partial rerun,
only successful parts retained by GitHub for the same run can carry over.
GitHub can assign a new job ID and attempt to a retained execution. When
the job finished before its new record was created, follow the same job
through prior attempts and match the run, head, runner, execution times,
steps and success. Missing or ambiguous history cannot authorize reuse.
The offline combiner, readiness gate and advisory report share this lookup.
A fresh execution still requires its own report.
Use the first part's start through the combined job's completion to measure
hosted elapsed time. The parts run concurrently and consume more total setup
time than one runner.

## Selection and omissions

[Check a single change and its downstream tests](validation-selection.md) before relying on a combined selection.

[Shared routing](../scripts/ci/selection.py) follows imports in reverse from
changed Python tests or helpers, including relative imports, re-exporting
test modules and cycles. It also records subprocess consumers that imports
cannot describe. Inspect the fixture itself first, then the commands that exercise its consumers.

```sh
.venv/bin/python scripts/ci/selection.py tests/novig_paper_fixture.py
.venv/bin/python scripts/ci/fast_checks.py --plan --paths tests/novig_paper_fixture.py
```

Use the same module for portable Python, client and syntax report identities.
Update suite membership in `scripts/ci/suites.json`, omissions in
`python-policy.json` and owner mappings in `lane_targets.py`.
The runner and evidence reader share names. The combiner verifies ordered
part membership. The reader independently checks required completion,
JUnit identities and counts against collection.

Direct importers include helpers. Reachable test modules include indirect
consumers and omit helper-only files. The trace exits unsuccessfully on
uncertain ownership. It cannot prove which tests executed. Check the selected
commands and their JUnit results separately. The portable automation
module excludes `AutomationSQL`, which runs in a disposable cluster. The
browser and SQL consumers also include the signed-in system replay.

[Lane targets](../scripts/ci/lane_targets.py) define the PostgreSQL and
browser runtime requirements. A focused publication rule adds to applicable
Dashboard, paper and SGO obligations. [Portable suites](../scripts/ci/suites.json),
[Python policy](../scripts/ci/python-policy.json) and the
[Node catalog](../scripts/ci/browser-suites.json) classify test files and
record exclusions. The policy separates SQL-only modules from optional
historical modules. Six [retained-input replays](development.md#historical-replay-with-retained-inputs)
are outside ordinary discovery. DA separation has additional cases beyond
the four registered shards. Its optional Chromium walkthrough requires
`postgres.py --da-separation --da-browser` with a fresh report directory.

Local unknown or deleted inputs expand to registered behavior lanes. Every
nonempty local selection and each focused release check validates guide links,
including when only the target changes. Local prose edits under `docs/` run
just that check. Focused release always retains source and data/math
checks, even for an unchanged installed SHA. Unresolved paths or an ambiguous
base expand to all focused application rules, CI regressions and client checks.
These are curated application rules, not an exhaustive runtime dependency graph.
For dynamic imports and subprocesses, add a named consumer or retain fallback.
Changes to frontend assets, generated inputs and client helpers exercise
generated drift and the registered Node clients. Changed Python wrappers
run under pytest. The two selectors share ownership but have different scopes.
Plans retain paths, commands and fallback reasons. No test results are cached.

The local [contract runner](../scripts/ci/check_contracts.py) compares default
pytest collection with the catalog and reconciles the focused regression JUnit
report with collected IDs. Missing modules, unowned SQL classes, stale selected
cases and unexplained omissions fail. Full validation reconciles each lane
against the quality job's collection and exact shard targets. Node suites
require successful exits and a completion line. Failed, cancelled or
unexpectedly skipped dependencies cannot produce readiness. A cancelled run
with no final result provides no evidence.

## Documentation integrity

After [installing CI tools](development.md#install-tools), stage new files
and run `.venv/bin/python scripts/ci/docs.py` from the project root. Full
validation runs the same check. It reads the working contents of files in
the Git index. The 73 core guides are required even after deletion. All other
tracked `.md` files enter automatically, including engineering history and
script guides. The [validator](../scripts/ci/docs.py) names 13 frozen inputs
individually. These application snapshots and comparison oracle policies are
data with pinned bytes. A new guide alongside them still enters validation.

Use relative Markdown links for required files, including source references.
The destination must be tracked, or a directory with tracked content.
The check follows inline and reference links, images and HTML href/src
attributes, decodes URL escapes, and verifies Markdown headings, explicit
anchors and source line bounds. Review dated line numbers against the
original revision for meaning. Examples in code blocks and external web
and email destinations are outside this check.

Only four dated records retain private evidence links. The
[phase 2 queue](engineering/phase2-20261122/queue.md),
[occurrence study](engineering/pregame-occurrence-matching-20261218.md),
[Paper execution record](engineering/novig-paper-execution-20261218.md) and
[delivery handoff](engineering/source-to-dashboard-handoff-20261220.md)
identify those paths in their introductions. Only direct paths under the
repository's `.local/` and `test-results/` in these labeled histories count
as optional. Every other reference in those files remains required. Keep
new instructions reproducible from Git and point to a release or workflow
for hosted proof. Keep private receipts outside Git.

## Focused qualification for direct pushes and manual recovery

The candidate job verifies the PR or selects tests. After selection, focused
checks and any required Full validation run in parallel on the exact SHA.
Preparation requires either a PR proof with focused execution skipped or
a selection with successful focused execution. It also checks the required
Full result independently. Keep the focused suite intact. The December 27
maintenance selection included 96 SQL cases outside the four standard shards
and a separate system replay. Parallel execution trades one checkout and job
start for a shorter path when both suites pass. Both can consume time on a
failure. Narrow recovery only runs the selected suite. The
preparation job has 110 seconds for setup, source validation, image verification
and publication on the fast release path. GitHub queue time, candidate
validation and host rollout are measured separately. Failure in either job
prevents a production handoff.

After locked tool installation, independent local image builds overlap the
proxy and remaining validation. The publisher waits for both and checks
current main again before writing role or cache tags. An incomplete registry
write cannot produce a deployment manifest. Every selected check, the proxy
check and all image identities must pass before SSH handoff. A successful preparation
emits the checked SHA, exact role digests and role input fingerprints. After
handoff, the deployment job waits for the
host's health checks and any rollback under the host's existing Compose wait limits.

The focused job runs browser, SQL and portable checks concurrently. Larger
SQL selections are split by estimated module cost. Each batch uses its own
disposable cluster, 900-second process limit and report directory. At most
two SQL batches run at once alongside the other lanes. The planner aims for
300 seconds of standalone module work per batch to allow for contention
with the other checks. The estimates only determine grouping. They cannot
omit a target or change which cases must pass. When both storage maintenance
and experiment acquisition are selected, maintenance runs separately to
keep its process state out of the acquisition tests. The preparation
job verifies the portable, browser, system replay and SQL proofs selected for its SHA and runs lint,
workflow and publishable source checks before SSH handoff. Local focused
validation runs SQL alongside portable checks.

The focused portable run logs each case by name. If a case exceeds 60
seconds, pytest dumps thread stacks to the job log and exits unsuccessfully.
A separate 900-second process limit also covers collection and shutdown.
The runner joins the other selected checks and records the failure in
`metrics.json`. A list of collected cases alone cannot authorize release.

The focused job checks the test reports before it emits its verified SHA.
The planner, preflight and preparation recompute a common identifier over
the comparison, commands and browser targets. A stale checkout, invalid
comparison, inconsistent lane flags or missing mandatory baseline fails.
Each selected module or node must have executed a required case. Each
pytest process records its selected IDs before execution. Its report must
contain each ID once, including all parameters. Client checks share the
portable preflight proof when selected. A missing
report or SQL shard, a malformed report, or a skipped required case fails
preflight even when the test command exits zero. The
[test policy](../scripts/ci/python-policy.json) records the exact optional
cases and their skip reasons, including optional WebKit checks in the Chromium
lane. The retained preflight metrics record report validation time separately.

The source-to-screen replay starts without study capture workers. It compares
committed price and depth revisions with visible Markets rows and open offer
details, exercises withdrawal and expiry, and checks original export and web
restart. Study timing and retained outcomes have separate fixture coverage.

The focused contracts cover exact reference/EV/cashflow arithmetic, collection
budget and Stop guards, checkpoint timing and persistence, lossless export, and
the deployment paths affected by the change. Storage/migration changes add a
small disposable PostgreSQL check. Disposable class fixtures clone a sealed empty
schema keyed to the exact migration manifest. Fresh migrations run once; each
class keeps its own database, validates the complete migration ledger and gets a
distinct storage epoch. A clone-isolation regression checks data and DDL separation. Private proxy smoke verifies owner access and
credential stripping. Current-main identity is checked before build and before
SSH handoff. The full disposable Compose rehearsal is in Optional diagnostics.

The [selector](../scripts/ci/fast_checks.py) compares the exact candidate against
the newest same-workflow receipt whose successful SSH result confirms hosted
deployment. It verifies the receipt's revision against the `main` workflow run
and requires an ancestor comparison. A fixture-only follow-up therefore keeps
the earlier failed application's changes and migration in the release plan.
Publish-only runs and failures before SSH leave the prior base eligible. A
missing receipt leaves it eligible only for a complete first-attempt inventory
in a known workflow shape, with distinct jobs bound to the run, attempt and
SHA. The one handoff must be skipped with zero steps. A cancelled handoff,
a missing step list or a partial matrix cannot prove that. The next plan compares against the last verified installed revision and
includes changes carried over from the failed candidate.
Ambiguous deployments, missing receipts, divergent history and capped comparisons
broaden the focused checks and record why. A skipped rerun leaves earlier deploy
attempts unresolved. After an out-of-band host image
rollback, manually dispatch CI with `broaden_validation=true` to qualify the
candidate without relying on an older deployment receipt.

The planner passes the same selection to focused checks and preparation.
The focused job passes verified revisions to preparation. Changed Python tests run in their owning portable, disposable
PostgreSQL or Playwright lane. Browser fixtures that need PostgreSQL use a
disposable cluster in the browser job. Selected checks must pass before release.
The run summary and `test-results/fast` retain the paths, commands and durations.
Source lint, workflow syntax and secret checks remain baseline checks.

The candidate preflight runs the signed-in SportsGameOdds system replay when
covered collection, publication, role startup, or product UI paths change. A
reprice and withdrawal cross the fixture provider, normal collector, PostgreSQL
16, and Chromium. Evidence must identify the exact selected case and candidate
revision. The case duration is reported separately from the 110-second release
preparation budget.

The fast path does not run public-user journeys, broad browser matrices,
legacy-removal assertions, every historical test or every SQL shard.
It does not assert complete regression coverage, calibrated probabilities, live
fills or profitable trading. Do not add a test solely to prove an old feature or
workflow was removed.

## Personal release

Only current `main` deploys automatically to [the personal workspace](https://predict.dock108.dev/).
The preparation job reuses content-identified role images and BuildKit layers
and publishes pinned digests. Only the handoff step receives the restricted
`hetzner` SSH credential. Publish-only runs can write to the registry without entering that environment.
Validate-only runs cannot start the package writer or handoff.

The [publisher](../deploy/fast-release.py) records a separate registry history
for web, collector and archive in the preparation artifact's
`release/metrics.json`. A missing input tag permits a build. Authentication
errors, unavailable registries, throttling and ambiguous failures stop the
release. Keep raw registry output out of the artifact.

Each role publishes its input tag before the cache aliases are updated.
After an interrupted upload or a missing-blob error, the runner waits for the
parallel uploads to finish and checks the affected tags again. It accepts a
matching published image and retries a missing write once, serially, using
the original local image ID. An older cache alias can be replaced on retry only
if it still matches the identity observed before the build.

A Docker pull can use local layers. Before emitting a deployment manifest the
runner also reads each pinned single-platform manifest from GitHub Container
Registry, verifies its digest, and checks the reported digest and size of
each remote configuration and layer. Missing data blocks handoff. These
checks share the existing 110-second fast preparation budget. Publication
recovery has no server credentials and cannot repeat deployment.

The host validates managed configuration and protected storage bindings, rolls
affected roles, checks all configured service health, and installs the matching
proxy/Compose/release files. Current and previous images remain available for
rollback. Obsolete-image cleanup runs only after a healthy release and preserves
both image sets and all container images. [Server operations](hetzner.md)

Automatic and manual handoffs share the same host lock through health checks
and any rollback. The host serializes handoffs as they arrive, preserving
pending requests even when a superseded preparation finishes late. It verifies
current `main` through GitHub while it holds that lock and checks the exact
role digests. It skips a superseded candidate and rejects unavailable or invalid
freshness evidence before rollout. Manual rescue runs use the same release
checks. For known v2 predecessors the runner can verify a
guard-only installation, recheck main and hand off the same candidate once.
Other unsupported handlers require the manual
[host guard bootstrap](hetzner.md#bootstrap-the-v2-release-guard).

### Release readback

Use this read-only sequence for the [engineering handoff](development.md#engineering-handoff).
Record the environment, UTC observation time and source of each fact.

1. Record the checkout branch, `git rev-parse HEAD`, `git status --short`
   and `git ls-remote origin refs/heads/main`. Match PR head, tested tree,
   merge and the relevant Actions run IDs and attempts. Record the latest
   successful validation separately from later failures or pending work.
2. Follow the [main workflow](../.github/workflows/ci.yml) to the
   [handoff runner](../deploy/fast-release.py). In the matching
   `personal-beta-<run>-<attempt>` artifact check `release/metrics.json`
   for the expected SHA, `status=PASS`, `publish_only=false` and
   `deployed=true`. Match the embedded run ID, attempt, mode and
   `PREDICT_RELEASE_DEPLOYED` receipt to the SHA and ordered web, collector
   and archive digests. For older artifacts consult the retained release
   log privately. Check maintenance warnings even when installation passed. A passing
   preparation, publish-only run, guard receipt or superseded handoff
   cannot establish deployment. Keep this receipt as a point in time.
3. On the authorized host compare the [release log](hetzner.md#releases)
   and `current-images.env` with each configured container. Inspect only
   the role, image reference, build revision, input fingerprint, state and
   health. Compare the running digest with the manifest and receipt, and
   the role and input labels with that role’s `images[].role` and
   `images[].inputs` in the deployment metrics. The [input helper](../deploy/image-inputs.py)
   reads HEAD. Use its output only when HEAD is the release commit.
   Resolve each pinned registry reference with `docker image inspect`
   and compare its local `.Id` to the container's `.Image`. Registry
   digests and local image IDs identify different objects. A reused
   image may carry an earlier build SHA. Record both identities.
   Separate intentionally disabled roles from missing or unhealthy ones.
4. Check the running database image against the installed Compose pin.
   Read the active database's ordered `public.schema_migration` versions
   and checksums in a read-only transaction. Compare with the migrations
   for the release. A checkout filename cannot establish the applied schema.
   For a database transition verify the backup and cluster continuity.
   Check collector heartbeat, Stop and pauses, then the signed-in product
   separately. Recheck the release identity at the end to catch a rollout
   during sampling.

If evidence conflicts, list the observed state per role and schema as of
the read. Mark a mixed transition as partial. If a source is unavailable,
record what could not be checked, the last dated observation and the next
read needed. Never fill a gap from a green job. After rollback append the
failed candidate, observed recovery revision per role, database state and
remaining checks. Preserve both attempts even when the previous app opens.

| Example observation | Handoff result |
| --- | --- |
| B passes CI while A still runs and main advances to C | A observed, B validated, C pending verification |
| B has a release receipt but the enabled collector still runs A with different inputs | Partial rollout. Verify the collector and recheck all roles |
| All roles return to A after B, database unavailable | Application rollback observed. Schema and recovery remain unverified |

## Image qualification

The **Exact release image advisories** job runs alongside deployment. It scans
the three prepared role digests, both external stages and the Compose database
on Linux AMD64. The public artifact contains only `metrics.json` with identities,
coverage, aggregate severities and status. Keep the six full reports private.
An unavailable target makes the overall scan unavailable. Findings are advisory.
Scan or reporting errors fail the advisory job. Deployment runs independently,
so check the host receipt before considering any rerun. Use **Image security**
on current main to recover reporting without repeating a deployment.
Use Trivy schema 2 data published within the last 24 hours, allowing up to
five minutes ahead for clock skew. Both limits are inclusive in UTC.
[Trivy DB](https://github.com/aquasecurity/trivy-db) normally publishes
every six hours. Four intervals allow for publication and mirror delays.
The scanner checks `UpdatedAt` before and after scanning. The reporter
rechecks it before publication. Neither download time nor a digest override
extends that window. Missing or implausible dates, empty data or a changed
report checksum invalidate current evidence. Check UTC and registry health,
then retry the preview or use **Image security → Run workflow → main**.
Check the latest Security analysis if upload confirmation was lost. An
unconfirmed response cannot tell you whether GitHub processed the request.
The refresh scans current published inputs. It cannot attest an earlier release.

A clear result requires usable inventory and agreement with the exported config,
platform and applicable role labels. The scanner also compares the Debian, Alpine and
application inventories with isolated read-only queries against the same images.

The two Python stages inherit one pinned base. Both use the
[Alpine AMD64 archive lock](../deploy/alpine/SHA256SUMS). The image preview
installs it with networking disabled before building all roles. Compare the
raw base with the final images. Retain previous published images for rollback.
The raw input can carry advisories for packages patched or removed before
the locked wheel install. Run the signed-in replay to exercise password
verification and paged archive reads on the target C library.

### Locked Alpine packages

A successful Docker cache pull does not guarantee reuse of the package layer.
Actions caches the exact signed files separately by lock hash. The daily
vendor check restores or seeds the default branch cache. PR caches are scoped
to their merge refs and cannot seed main. On a release, the first role needing
a build fetches any missing files by exact name and checks the hashes. Other
roles share that result within the preparation budget. If all input tags exist,
no package download is needed. Docker verifies the hashes again and installs
only the listed files with Alpine signature checks and no index access.

Caches can be evicted. For a cold checkout run `sh deploy/alpine/packages.sh`
to populate the ignored directory before repeated builds. If a download fails,
check availability of the exact files. A checksum failure blocks installation.
Investigate the source and cache before replacing a suspect copy. Never accept
a new hash solely because the downloaded file differs.

If a revision has disappeared from both cache and upstream, use the pinned
Python base and its signed Alpine index to fetch reviewed replacements with
`apk fetch --no-cache` and exact `name=version` arguments. Verify the Alpine
branch and architecture in [packages.sh](../deploy/alpine/packages.sh) when
updating the base. Regenerate the lock with `sha256sum *.apk` in a clean
directory containing only those files. Review the version and hash changes,
the offline install, the six image inventories and the signed-in rehearsal
before merging. Both the lock and installer invalidate all three role tags.

### GitHub code scanning

Open [Security → Code scanning](https://github.com/dock108dev/predict/security/code-scanning)
and select **Predict Trivy**. Each high or critical advisory gets one result
per independently updated image family. An alert lists the affected packages,
versions, targets and any scanner-supplied fixes. Check whether a target is
build-only before judging runtime risk. The numeric bands encode Trivy labels
for GitHub and do not estimate exploitability. CodeQL runs separately.

The release job scans its exact manifest. A separate daily refresh at 07:23 UTC
resolves current main's published input tags to digests and checks role labels
before reporting. This refresh describes what main builds from published inputs.
Use the host receipt to identify what runs after a rollback or failed handoff.
Missing images, incomplete inventories, mismatched revisions and failed SARIF
processing require investigation. Never submit an empty fallback to clear alerts.

On a PR, the read-only preview verifies the merge commit’s first parent and
scans each changed supplier’s old pin with the same database as the candidate.
It compares target, advisory, package, installed version, severity and listed
fix before grouping. A missing required baseline fails the preview. There is
no second build of the three application roles or rescan of unchanged pins.
Their matches describe the candidate only. No conclusion about a change in
installed exposure or private decisions follows. PRs outside the image paths
do not run this preview.

Only trusted main jobs publish. They check the main tip and ask GitHub for
the last **Predict Trivy** main analysis using the existing token. A complete
prior result lets the summary flag changes in high and critical matches,
including supplier findings reaching a role. The databases may differ.
Changes describe scanner observations, including new disclosures. The
first run, older message formats, inaccessible or incomplete results mean
**comparison unavailable**. Check Security privately in that case. This
optional read cannot suppress the complete upload. Verify GitHub confirms
processing. The next successful comparison against the same rows adds no
warning. Overlapping runs may compare with the same predecessor.

To disable action reporting, append `--inventory-only` to the reporter in
the preview and both trusted jobs via a reviewed PR. Keep `--publish` on the
trusted jobs. This preserves validation, alert identities and release controls.

The daily and manual **Image security** workflow also runs **Check vendor
image digests**. It compares the exact PostgreSQL and Python tags with
their pinned digests. A warning and job summary show any new candidate.
Lookup failures fail that job independently of the Security upload. No
image is pulled, selected for release or approved by this check. Run
`python3 scripts/ci/image_updates.py` locally to see the same comparison.

For a private comparison use a clean set of build inputs from the checked commit.
Run this Bash block from the repository root with Docker and the development
environment available. Choose one advisory database digest for both builds.
Retain the baseline tags separately when qualifying a replacement.

```bash
set -euo pipefail
export DOCKER_DEFAULT_PLATFORM=linux/amd64
export TRIVY_DB_DIGEST="${TRIVY_DB_DIGEST:-$(docker buildx imagetools inspect mirror.gcr.io/aquasec/trivy-db:2 --format '{{printf "%s" .Manifest.Digest}}')}"
rev=$(git rev-parse HEAD)
evidence=$(mktemp -d)
.venv/bin/python deploy/image-inputs.py > "$evidence/inputs"
while read -r role inputs; do
    git archive "$rev" Dockerfile .dockerignore app pyproject.toml uv.lock deploy \
        scripts/live_coverage_census.py scripts/pipeline_storage_report.py scripts/sgo_runtime_census.sql |
        docker build --target "$role" --label "dev.dock108.predict.role=$role" \
            --label "dev.dock108.predict.inputs=$inputs" \
            --label "org.opencontainers.image.revision=$rev" -t "predict-check-$rev:$role" -
done < "$evidence/inputs"
export PREDICT_WEB_IMAGE=predict-check-$rev:web
export PREDICT_COLLECTOR_IMAGE=predict-check-$rev:collector
export PREDICT_ARCHIVE_IMAGE=predict-check-$rev:archive
.venv/bin/python scripts/ci/image_advisories.py --local --output "$evidence/scan"
PREDICT_REPLAY_PYTHON="$PWD/.venv/bin/python" PREDICT_CI_REPORT_ROOT="$evidence/replay" bash deploy/smoke.sh
```

To include a previous revision's supplier pins, add
`--compare-base "$base_sha"` to the local scan above, using the full commit ID.
Run `GITHUB_SHA="$rev" .venv/bin/python scripts/ci/image_sarif.py --directory "$evidence/scan"`
for the count summary. Keep the baseline and candidate reports private.

Compare the running image IDs with the local scan's Docker IDs. The exported
config hash binds Trivy's result to the saved platform image even when Docker
reports an index as the image ID. A local build cannot attest a registry push.
For exact published images use the matching prepared JSON in `RELEASE_MANIFEST`
on the checked revision with registry read access. Omit `--local`, use a fresh
private output directory and set `TRIVY_DB_DIGEST` from the retained metrics.
Confirm the database timestamp, extracted checksum and scanner pin match before
comparing results. If the database is no longer available, rescan both sets.

To reproduce old results, run **both** scans with the same explicit
`TRIVY_DB_DIGEST` and `--historical`. This permits old publication dates only.
Use the current scanner and reporter from trusted code. Historical results
are labeled, never published and cannot qualify a release. Compare complete
directories with the following command. Both must use the same scanner,
database digest, extracted checksum, metadata and historical mode.

```bash
GITHUB_SHA="$rev" .venv/bin/python scripts/ci/image_sarif.py --directory "$evidence/scan" --previous "$prior_scan"
```

If the pinned mirror download fails, the scanner checks Aqua Security's
registry once. Both pinned manifests must name the same single Trivy database
layer with identical digest, media type and byte count. The second download
uses a fresh cache. Metrics retain the requested mirror pin in `database`,
the alternate pin in `database_fallback`, the matched `database_layer`
and the extracted checksum. A mismatch or a second failure leaves coverage
unavailable. Retry only the failed scan job when the registry recovers.

For a PostgreSQL pin change, load both pinned AMD64 database images, set
`PREDICT_PREVIOUS_WEB_IMAGE` and `PREDICT_WEB_IMAGE` to the old and candidate
web tags, then run the wrapper from the checkout with project dependencies
installed (it prefers `.venv/bin/python`). Invoke
`bash deploy/rehearse-db-image.sh "$previous_postgres_pin"` with its full
`postgres:16-bookworm@sha256:…` reference. This disposable same-major check
requires compatible application schemas. The disposable application socket keeps the
previous image's ownership across the change. Both the private and shared
socket must work before the rehearsal can pass. It rehearses reopening the original
volume with later writes intact and restoring the earlier dump separately.
Also exercise the [installed guard](hetzner.md#bootstrap-the-v2-release-guard)
against the previous handler before rollout.

### Private image review

The security reviewer checks Security and the private queue on each refresh,
before release, by each expiry and on changed controls, vendor notices or
[CISA KEV](https://github.com/cisagov/kev-data) updates. Schedule deadlines
in the existing private record. Actions has no access to these decisions or
live exploitation data. Absence from KEV does not establish safety. Escalate urgent
applicable risk to the owner immediately.

1. Match the six inventories to the release and installed receipts. Check web,
   collector and archive separately. The Python input may change during build,
   uv is build-only and PostgreSQL is a separate runtime. Verify vulnerable
   code, reachable inputs and controls. Record evidence behind exclusions
   following [OpenVEX principles](https://github.com/openvex/spec/blob/main/OPENVEX-SPEC.md).
2. Compare available fixes and mitigations with supported vendor guidance.
   With no patch, investigate controls and record the next action. For an
   update, rehearse qualification and rollback, rescan and reconcile installed
   versions after authorization. Disappearance from a severity band or a
   changed digest alone cannot establish remediation.
3. For a local review, export the relevant existing records to a private
   JSON object outside the checkout. Use a trusted checkout and fresh private
   scan without `--compare-base`. Never give this file to PR code, Actions,
   logs or artifacts. No decisions are inferred from issue closure or pins.
   Only the owner can explicitly accept risk within a defined scope and term.

```bash
GITHUB_SHA="$rev" .venv/bin/python scripts/ci/image_sarif.py --directory "$evidence/scan" --review "$private_review"
```

Use a `decisions` array. Each entry requires the following fields.

| Fields | Content |
| --- | --- |
| `target`, `id`, `package`, `version`, `severity`, `fix` | Exact target name and Trivy vulnerability ID, package, installed version, severity and fixed version. Use an empty string for no listed fix. One decision per match. |
| `owner`, `rationale`, `triggers`, `expires` | Accountable person, evidence and next action, conditions for rechecking, and an exclusive timestamp with zone such as `2027-01-01T00:00:00Z`. |
| `status` | `investigating` or `open` retains follow-up without repeating a prompt. `monitor` tracks an assessed item. `not_affected` requires a justified exclusion. Use `accepted` only for recorded owner approval. |

Optional top-level `signals` maps advisory IDs to current evidence. Supply
`exploited` (boolean), `mitigation` (vendor reference) or `exposure` (control
or usage revision) when known. Record the reviewed signal object on the
decision as `signals` only after reassessment. Update the current exposure signal or remove a decision when
image identity or controls change beyond its scope. The reporter cannot evaluate free-text triggers.
Changed signals, expired or invalid decisions and missing high or critical
decisions need review. Recheck lower bands in the private inventory too.
Keep unresolved actions open until verified. An optional `--previous` adds
the paired scan comparison. No review input means unknown disposition.

## Optional extended checks

Use [Optional diagnostics](../.github/workflows/assurance.yml) for a
targeted check. Select the intended revision and exactly one scope.
The default `health` samples recent CI history. Its job must run successfully
when requested. The sample may still report unavailable history.

| Scope | Evidence |
| --- | --- |
| `security` | Both the combined Python locks and alternate runtime lock against current advisory data |
| `postgres` | The same four disposable SQL shards and result job as Full |
| `compose` | Local role builds, fresh storage, cutover and signed-in provider replay |
| `benchmark` | Two ordinary and two busy synthetic replays with samples |
| `all` | All five scopes, including health |

For example, `gh workflow run assurance.yml --ref main -f scope=postgres`
requests only storage after the workflow changes are on main. The summary
requires every selected job to succeed and every other job to skip. No
diagnostics dispatch qualifies a release. Full still accepts
`full_diagnostics=true` to exercise behavior after a quality failure.
A failed quality result always fails readiness. Dependabot and managed
security scanning are separate.

The pre-simplification tests and workflow sources were preserved at commit
`02cd1286e5d1c527b4fd854f778f7bbe0f7399e5` and in a verified private source archive
on the owner's Mac. Those archived files are not normal CI inputs. Existing
mathematical and data-integrity fixtures remain reusable without reviving old
product acceptance requirements.

## Local reproduction

Use the existing [development environment](development.md#install-tools).

```sh
.venv/bin/python scripts/ci/check_contracts.py
.venv/bin/python scripts/ci/affected.py --base origin/main --plan
.venv/bin/python scripts/ci/fast_checks.py --plan
.venv/bin/python scripts/ci/fast_checks.py --preflight --paths tests/novig_paper_fixture.py
.venv/bin/python scripts/ci/fast_checks.py
.venv/bin/python scripts/ci/fast_checks.py --paths app/research/experiment.py
.venv/bin/python scripts/ci/fast_checks.py --browser --paths browser_tests/dashboard_workspace_support.py
```

The plan prints the precise selected commands and browser targets.
Use `--preflight` to run the selected browser, SQL, client and portable
checks together. The default local fast command leaves browser execution
to `--browser` or `--preflight`. Use the Caddy setup for
[system replay](development.md#sportsgameodds-system-replay) and keep the
revision fixed throughout execution. The focused artifact contains
`metrics.json`, selected node inventories, JUnit and replay results. Local
execution uses disposable fixtures. Set `PG_CONFIG` to PostgreSQL 16's
`pg_config` for selected SQL and browser checks. The browser checks use the
locked Playwright environment and Chromium from the Full validation setup.
Browser lock and hosted setup edits select a Chromium smoke. The local affected
selector runs SQL-backed browser targets inside the disposable PostgreSQL harness.
Receipt-audit backend changes select the API and evidence-reader tests in the
portable lane, the receipt and revision joins in PostgreSQL, and the owner
audit journey in Chromium.
When selected, Dashboard win-target journeys run in Chromium against disposable
PostgreSQL. See `lane_targets.py` for the required phone, split-view and
cross-screen revision checks. The two reports for Full validation
retain the offline browser cases and the separate disposable SQL browser cases.

For a specific changed owner, running its narrow regression directly remains
appropriate. Full local subsystem routing and explicit extended assurance remain
available when a named investigation needs them; they are not the routine release
checkpoint. Keep unchanged historical tests out of a new repair's completion gate.

## Evidence and timing

A paired Apple Silicon Python 3.14.5 replay used the same three changed
paths at [cb7ca5ce](https://github.com/dock108dev/predict/commit/cb7ca5ce51dc02fc8455b54c5cf9faa50abfabc9)
against `903d78f2`. One fresh pytest process per arm measured portable
application checks only. The 19 selected targets passed 190 cases in
4.31 seconds wall time and 3.24 CPU seconds. All focused application
rules selected 87 targets and passed 1,366 cases in 52.33 seconds wall
time and 26.50 CPU seconds. The measured selection overhead was 2.29
seconds versus 0.02 seconds. This supports retaining selection with broad
fallback. This one pair excludes CI tooling tests, SQL, browser execution,
runner setup and queue time. It cannot establish hosted savings.

A separate 20-run main CI sample on December 20, 2026 from
[16:12 UTC](https://github.com/dock108dev/predict/actions/runs/50648664354)
through [23:30 UTC](https://github.com/dock108dev/predict/actions/runs/50695015623)
contained 13 successes, three failures and four cancellations. Among the
16 non-cancelled runs the medians were 3 seconds to first job start,
390 seconds from creation to last job completion, 438 summed job seconds
and 219.5 seconds for selected test execution. These mixed changes describe
runner work and feedback time separately. A [successful superseded run](https://github.com/dock108dev/predict/actions/runs/50681616600)
skipped deployment. The [next deployment](https://github.com/dock108dev/predict/actions/runs/50682094632)
retained all seven paths since the prior verified installation.

The run summary distinguishes focused validation, image cache/build, proxy
check, publication and installed deployment. A green focused result describes its
selected contracts. A full-validation result describes the separately executed
suite. Keep both distinct from actual source acquisition, research coverage,
probability quality and trading results.

Record preparation, including setup and cold downloads, against its 110-second
budget. Record host rollout, GitHub queue and migration time separately.
The handoff artifact contains sanitized metrics only. After a
disconnect, check `/srv/predict/last-release.log` and the active image digests
before retrying.

On December 3, 2026, GitHub reported zero effective rules for `main` and no
classic branch protection. The candidate and release dependency above is the
deployment gate. The push and guarded runs for `93905417` selected the same
22 paths against the same installed base. They spent 54 and 69 seconds on
selected preflight, and their release checks took 4.6 and 5.2 seconds. The push
passed preflight but stopped at the host's pending-schema guard. The guarded
run independently verified and deployed the candidate. These timings predate automatic PR validation and reuse.
[Push run](https://github.com/dock108dev/predict/actions/runs/47262045757) ·
[Guarded run](https://github.com/dock108dev/predict/actions/runs/47262044745)
