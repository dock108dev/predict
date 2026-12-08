# Private beta CI and deployment

Predict has one owner and one active working copy on `main`. Normal CI protects
data, calculations and the personal server. It does not qualify a public launch,
multiple users, onboarding, marketing or an enterprise release process.

## Required checks

[Pull request checks](../.github/workflows/pull-request.yml) give pre-merge
feedback on the proposed merge revision. The job checks source, docs, generated
assets, default test collection and the local selector. It uses read-only
repository permissions and fixture tests. It is advisory under the current
GitHub branch settings. The main-branch deployment gate
continues to own affected runtime and release checks.

[CI](../.github/workflows/ci.yml) runs on pushes to `main` and manual dispatch.
A required candidate job selects tests and runs the affected Playwright,
PostgreSQL and portable checks against the exact candidate revision. The
personal release job performs source validation, cached image verification and deployment
within its existing two-minute runner budget. GitHub queue time and candidate
validation are recorded separately. Failure in either job blocks deployment.

After locked tool installation, focused validation runs alongside private-proxy
checks and image preparation/publication. Every selected check, the proxy check
and all image identities must pass before SSH handoff. Publishing a candidate
image does not authorize its deployment. This overlaps independent work while
preserving the server rollout allowance and the two-minute job limit.

The candidate job runs browser, SQL and portable checks concurrently. Larger
SQL selections use two isolated clusters with separate reports. The release
job verifies the portable and SQL evidence for its candidate SHA and runs lint,
workflow and publishable source checks before SSH handoff. Local focused
validation runs SQL alongside portable checks.

The candidate job checks the test reports before it emits its verified SHA.
Each selected module or node must have executed a required case. A missing
report or SQL shard, a malformed report, or a skipped required case fails
preflight even when the test command exits zero. The
[test policy](../scripts/ci/python-policy.json) records the exact optional
cases and their skip reasons, including optional WebKit checks in the Chromium
lane. The retained preflight metrics record report validation time separately.

The focused contracts cover exact reference/EV/cashflow arithmetic, collection
budget and Stop guards, checkpoint timing and persistence, lossless export, and
the deployment paths affected by the change. Storage/migration changes add a
small disposable PostgreSQL check. Disposable class fixtures clone a sealed empty
schema keyed to the exact migration manifest. Fresh migrations run once; each
class keeps its own database, validates the complete migration ledger and gets a
distinct storage epoch. A clone-isolation regression checks data and DDL separation. Private proxy smoke verifies owner access and
credential stripping. Current-main identity is checked before build and before
SSH handoff. The full disposable Compose rehearsal remains in manual validation.

The [selector](../scripts/ci/fast_checks.py) compares the exact candidate against
the newest same-workflow receipt whose successful SSH result confirms hosted
deployment. It verifies the receipt's revision against the `main` workflow run
and requires an ancestor comparison. A fixture-only follow-up therefore keeps
the earlier failed application's changes and migration in the release plan.
Publish-only runs and failures before SSH leave the prior base eligible. A
cancelled run without a receipt also leaves it eligible if the exact attempt
shows that the browser check blocked the release before any deploy step ran.
Ambiguous deployments, missing receipts, divergent history and capped comparisons
broaden the focused checks and record why. After an out-of-band host image
rollback, manually dispatch CI with `broaden_validation=true` to qualify the
candidate without relying on an older deployment receipt.

The candidate job records the comparison and passes the same selection and
successful portable and PostgreSQL preflight revisions to the release job. Changed Python tests run in their owning portable, disposable
PostgreSQL or Playwright lane. Browser fixtures that need PostgreSQL use a
disposable cluster in the browser job. Selected checks must pass before release.
The run summary and `test-results/fast` retain the paths, commands and durations.
Source lint, workflow syntax and secret checks remain baseline checks.

The fast path does not run public-user journeys, broad browser matrices,
legacy-removal assertions, the historical test-catalog gate or every SQL shard.
It does not assert complete regression coverage, calibrated probabilities, live
fills or profitable trading. Do not add a test solely to prove an old feature or
workflow was removed.

## Personal release

Only current `main` deploys to [the personal workspace](https://predict.dock108.dev/).
The same job reuses content-identified role images and BuildKit layers,
publishes pinned digests and invokes the restricted server
release. Provider credentials never enter CI. GitHub's temporary token supplies
registry access; the existing `hetzner` environment supplies restricted SSH access.

The host validates managed configuration and protected storage bindings, rolls
affected roles, checks all configured service health, and installs the matching
proxy/Compose/release files. Current and previous images remain available for
rollback. Obsolete-image cleanup runs only after a healthy release and preserves
both image sets and all container images. [Server operations](hetzner.md)

A superseded revision is skipped instead of replacing newer code. Manual rescue
runs use the same focused checks and release behavior. No second manual deployment
workflow or separate full-suite success is required for ordinary private use.

## Optional extended checks

[Full validation](../.github/workflows/full-validation.yml) preserves broader
regression, browser, package/security and four-shard PostgreSQL checks for an
explicit investigation. It is manual-only and outside the two-minute normal
release path. Its optional `compose_rehearsal` input boots disposable storage and
all role images, then rehearses web replacement without provider credentials.
The older focused [assurance workflow](../.github/workflows/assurance.yml)
is also manual-only. Neither adds a hidden nightly or weekly full-test gate.
Dependabot and GitHub dependency alerts remain separate.

The pre-simplification tests and workflow sources were preserved at commit
`02cd1286e5d1c527b4fd854f778f7bbe0f7399e5` and in a verified private source archive
on the owner's Mac. Those archived files are not normal CI inputs. Existing
mathematical and data-integrity fixtures remain reusable without reviving old
product acceptance requirements.

## Local reproduction

Use the existing [development environment](development.md#install-tools).

```sh
.venv/bin/python scripts/ci/fast_checks.py --plan
.venv/bin/python scripts/ci/fast_checks.py
.venv/bin/python scripts/ci/fast_checks.py --paths app/research/experiment.py
.venv/bin/python scripts/ci/fast_checks.py --browser --paths browser_tests/test_dashboard_workspace.py
```

The plan prints the precise selected commands and browser targets. Local
execution uses disposable fixtures. Set `PG_CONFIG` to PostgreSQL 16's
`pg_config` for selected SQL and browser checks. The browser checks use the
locked Playwright environment and Chromium from the Full validation setup.
Browser lock and hosted setup edits select a Chromium smoke. The local affected
selector runs SQL-backed browser targets inside the disposable PostgreSQL harness.
Full and focused validation require both Dashboard win-target cases to execute
in the PostgreSQL-backed Chromium lane. The two reports for Full validation
retain the offline browser cases and the separate disposable SQL browser cases.

For a specific changed owner, running its narrow regression directly remains
appropriate. Full local subsystem routing and explicit extended assurance remain
available when a named investigation needs them; they are not the routine release
checkpoint. Keep unchanged historical tests out of a new repair's completion gate.

## Evidence and timing

The run summary distinguishes focused validation, image cache/build, proxy
check, publication and installed deployment. A green focused result describes its
selected contracts. A full-validation result describes the separately executed
suite. Keep both distinct from actual source acquisition, research coverage,
probability quality and trading results.

Measure the complete job, including setup and release, against the two-minute
budget. Cold downloads, runner queue and exceptional migration work must remain
visible. Preserve backups and data guards while optimizing measured bottlenecks.

On December 3, 2026, GitHub reported zero effective rules for `main` and no
classic branch protection. The candidate and release dependency above is the
deployment gate. The push and guarded runs for `93905417` selected the same
22 paths against the same installed base. They spent 54 and 69 seconds on
selected preflight, and their release checks took 4.6 and 5.2 seconds. The push
passed preflight but stopped at the host's pending-schema guard. The guarded
run independently verified and deployed the candidate. Both modes continue to
run their own checks. A cross-run reuse contract would need exact candidate,
policy, installed comparison, target coverage, and successful report identities.
[Push run](https://github.com/dock108dev/predict/actions/runs/47262045757) ·
[Guarded run](https://github.com/dock108dev/predict/actions/runs/47262044745)
