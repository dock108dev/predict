# Predict Actions governance and security decisions

Checked on December 31, 2026 UTC using the read-only queries below.
The owner controls policy changes, bypass, merge and release. Recheck the
current objects before relying on these observations.

## 1. Restrict the production environment to main

[Environment settings](https://github.com/dock108dev/predict/settings/environments)
for `hetzner` use selected branches with just one entry, branch `main`.
No PR merge ref or tag is eligible. Administrator bypass remains enabled.
Only the handoff in [CI](../../.github/workflows/ci.yml) requests this
environment, after preparation and only in enabled deploy or maintenance
mode. Check the ref, release mode, enable flag and manifest if admission
fails. Verify admission at a separately authorized handoff. Never test
eligibility by exposing the credential to PR code.

## 2. Require one PR check before normal merges

[Main ruleset 27599510](https://github.com/dock108dev/predict/rules/27599510)
is active on the default branch. It requires a PR, one approval and
`CI readiness` from GitHub Actions (App 15368). It dismisses stale approvals
and blocks deletion and force pushes. Repository role 5 retains always-bypass
authority. Requiring an up-to-date branch is off.

[Full validation](../../.github/workflows/full-validation.yml) reserves
`CI readiness` for PRs. Other runs report `Validation result`. A rerun of a
historical workflow can still use older job names. Check the event and
candidate before relying on a passing name.

| Situation | Expected effect and verification |
| --- | --- |
| Current PR | Check the latest head in the merge box and list check runs. Expect one current PR readiness job from App 15368. Follow its link to verify the tested merge, both parents, artifact, attempt and requested coverage. |
| Failure, missing check, supersession | A failed or pending gate prevents an ordinary merge. A cancelled older run cannot qualify a newer revision. The gate runs even after failed dependencies because [skipped and neutral results can count as passing](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches#require-status-checks-before-merging). Check the latest attempt explicitly. |
| Merge, squash or rebase | Main can reuse a successful same-repository proof only for the exact pushed tree and matching tested base. A verified older ancestor or empty PR association triggers fresh focused and Full validation. Ambiguous association or inconsistent evidence stops automatic release. |
| Stale base | [Non-strict](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets#require-status-checks-to-pass) allows merging after main advances. A strict rule would force branch updates and additional PR runs in exchange for testing a newer combination before merge. |
| Fork | The repository requires first-time contributor approval to run. [Fork PRs](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflows-in-forked-repositories) get a read-only token and no ordinary secrets. A successful PR check can satisfy the merge rule. The release verifier rejects an associated cross-repository proof. Use a reviewed same-repository PR for ordinary automatic release. |
| Bypass | The existing actor can still bypass the PR rule. Main CI independently qualifies or refuses the revision. A required job name and App cannot guarantee the contents of an editable workflow. Review workflow changes and preserve the independent release verifier. |

Use these read-only checks from an authenticated checkout.

```bash
repo=repos/dock108dev/predict
gh api "$repo/environments/hetzner"
gh api "$repo/environments/hetzner/deployment-branch-policies"
gh api "$repo/rulesets/27599510"
gh api "$repo/rules/branches/main"
head_sha=$(gh pr view --json headRefOid --jq .headRefOid)
gh api --paginate "$repo/commits/$head_sha/check-runs?per_page=100" \
  --jq '.check_runs[] | select(.name == "CI readiness") | [.app.id, .conclusion, .details_url]'
```

## Code and evidence boundaries

* GitHub reported default read permissions and no Actions approval authority
  for reviews. Repository-wide SHA enforcement is off. Checkout, setup-python,
  setup-node, setup-uv, upload-artifact and download-artifact references
  matched their upstream version tags at review. Keep full SHA pins and
  non-persistent checkout credentials. Review Dependabot proposals before
  advancing a pin.
* The shared setup uses hash-locked dependencies, with separate uv cache
  suffixes for validation and preparation. [PR caches](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching#restrictions-for-accessing-a-cache)
  are limited to the PR merge ref. Base caches can be readable by PRs.
  Cache no secrets, private logs or release proof. Checksum-verified validators
  and the digest-pinned replay proxy replace reusable extracted binaries in
  the package-write job. Retain platform-managed security scanning and caches.
* Full, Diagnostics and the CI candidate have no package-write or SSH scope.
  Only preparation can publish. Advisory scanning reads packages without
  production credentials. Handoff has read access and receives the restricted
  SSH key only in the handoff step. Current main is checked again under the
  host lock. Do not add cancellation to that path.
* Retain only [sanitized release receipts](../hetzner.md#releases) and
  aggregate advisory metrics publicly. Keep detailed scanner inventories,
  private installation logs and operational evidence restricted. A scanner
  outage is unknown coverage. Findings remain advisory pending an explicit
  decision on thresholds, reachable inputs, available fixes and exceptions.
  Reassess each exact image and advisory database under the
  [release procedure](../CI.md#personal-release) before relying on any
  prior risk decision.
