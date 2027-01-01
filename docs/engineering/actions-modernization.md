# Predict Actions decision register

Follow the [runbook](../CI.md) for commands, [deployment procedure](../hetzner.md#releases)
for authorized recovery and [security review](actions-security.md) for the
two owner decisions. Baseline revision is `9841af87`.

## Execution and trust

```mermaid
flowchart TD
  PR[PR test merge] --> Q[Quality and measurement choice]
  PR --> Extra[Compare parents and check supplemental SQL]
  Extra --> Q
  Manual[Manual Full] --> Q
  Push[Current main push] --> Match{Newest associated PR proof}
  Match -->|exact base and tree| Prepare
  Match -->|invalid| Stop[Refuse release]
  Match -->|absent association or older verified base| Focus[Bound focused preflight]
  Mode[Manual CI on current main] --> Focus
  Focus -->|push fallback, validate-only or unknown history| Q
  Focus -->|known manual release comparison| Prepare
  Q --> Offline[12 offline parts and reducer]
  Q --> Browser[Chromium and signed-in replay]
  Q --> Storage[4 PostgreSQL shards and reducer]
  Offline & Browser & Storage --> Measure[Coverage if requested]
  Q & Offline & Browser & Storage & Measure --> Gate[Readiness and separate advisory signals]
  Gate -->|combined CI and publication requested| Prepare[Overlap checks, proxy and builds]
  Prepare --> Join[Require success and current main]
  Join --> Publish[Publish and verify three remote digests]
  Publish --> Scan[Digest advisories]
  Publish -->|enabled deploy or maintenance| Host[Protected SSH and locked host checks]
  Host --> Receipt[Installation receipt or reconcile]
  Receipt -.-> Focus
  Diagnostics[Manual diagnostics] --> Storage
  Diagnostics --> Optional[Audits, history, Compose, benchmark]
  Optional & Storage --> Summary[Requested jobs and intentional skips]
```

The storage node represents separate calls. Diagnostics never reaches Full
readiness. On an ordinary PR the quality job must pass before fan-out. Only
a manual Full override can continue collecting behavior evidence on failure.
PR supersession cancels older PR runs. No cross-event cancellation, release
cancellation, new schedule, external runner or paid service was added.

## What changed and why

| Area | Decision and evidence |
| --- | --- |
| Installed comparison | [51864909848](https://github.com/dock108dev/predict/actions/runs/51864909848) returned five jobs with a skipped combined placeholder. The old recognizer discarded the previous receipt. Replaying the 36 paths from `56398d3d` to `9841af87` selects 26 portable, 5 SQL and 16 browser targets. Unknown history selects 116, 59 and 17 at this revision, including Admin and the four whole SQL modules. Known paths survive capped comparison fallback. |
| Evidence | [50894783403](https://github.com/dock108dev/predict/actions/runs/50894783403) failed publication repair while its quality report said PASS. The job and report now both require the PR steps and readiness rechecks actual results. Keep the [separate fixtures and skip policies](actions-parity.md). |
| Coverage and release | [PR #149](https://github.com/dock108dev/predict/pull/149) ran both manual and PR Full. Request the [PR comparison](../validation-coverage.md) before the event. A verified identical tree avoids a second test run on main. Keep focused plus Full when the validated base changes or the association is missing. |
| Workflow cleanup | The handoff step invokes the checked publisher directly. Its tests cover receipts, stage failures, rollback and sanitized output. The unused standalone release reporter and single-command composite are retired. The assurance reporter now enforces five manual scopes. Merge-queue display fields are gone. Historical evidence readers remain. |
| Shared storage | Keep both the reusable result and its small reducer. Full and diagnostics depend on its failure propagation. No in-tree reader of the output was found, but external use is unverified. The reducer took four seconds on the last combined main run. Avoid changing the public output contract for no observed runner savings. |
| Toolchain | One setup action replaces separate fast and ordinary installers. Both use the same pinned uv, Python action, lock validation, hash checks, editable install and dependency checks. Preparation skips Node and always verifies downloaded validators when required. PRs and preparation have separate cache keys. Pinned Caddy comes from the replay image. |
| Setup trial | On macOS arm64, two clean Python 3.14 environments per installer used both locks and fresh then reused caches. The installed versions matched. pip took 13.69 and 9.27 seconds, uv 0.13.1 took 11.45 and 0.36. This excludes Python provisioning and hosted cache transfer. Keep the full hash checks. |
| Timing | [Four SQL shards, one PDF owner and twelve offline parts](actions-performance.md). The eight-part queue result was inconclusive. Retain the early quality gate. Use existing Rust tools, keep the scheduling experiment outside CI. The coverage combiner and manual benchmark now have runner timeouts, separate from the existing ordinary 110-second preparation budget. |
| Shell review | Parse all deployment and offsite shell entry points. ShellCheck found a negated grep that could let rollback keep the candidate header. An injected failure now stops the proxy smoke. Other findings involve intentional literal fixture hashes, an externally visible continuity marker, trap-time quoting and arithmetic style. Keep actionlint and the runtime rehearsals. |
| Signals | Retain advisory complexity and duplicate analysis. Check vendor tag drift separately. Keep hosted benchmarks opt-in for comparable Linux measurements. The baseline reader accepts historical schedules and manual Full on exact main. Missing history is unavailable. No periodic run, automatic AI finding gate, new coverage threshold, artifact purge or branch cleanup is justified. Keep historical packaging and evidence tools used by replay and oracle tests. |

## Recovery

A failed preflight, ambiguous proof, missing measurement or failed reducer
requires correcting the cause and qualifying the new candidate. Never borrow
an earlier passing run. A partial rerun can inherit only verified successful
executions. A new release attempt needs a matching prepared manifest.
Preserve failed evidence. Revert a broken workflow change through a reviewed
PR and repeat the affected checks. After a suspected handoff use the
[host reconciliation procedure](../hetzner.md#releases) before any retry.
Reverting code cannot revert data or reconcile an in-progress installation.
