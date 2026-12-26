# Predict Actions governance and security decisions

Reviewed against GitHub and the [CI workflow](../../.github/workflows/ci.yml)
on December 26, 2026 UTC. Both decisions belong to Mike. No repository
settings changed. Each change can be made independently. Read the current
objects again before editing, retain private snapshots and reconcile any drift.
Neither decision grants permission to merge, release or run maintenance.

## 1. Restrict the production environment to main

**Recommend approval.** [Environment settings](https://github.com/dock108dev/predict/settings/environments)
for `hetzner` use selected branches. GitHub still listed branch rules
`main` (66632531) and `refs/pull/*/merge` (66633872), no required reviewer
or wait timer, and administrator bypass enabled. The second pattern
[admits pull requests](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments#deployment-branches-and-tags).
A same-repository PR can change workflow code. The checked-in job guard
alone cannot provide the same protection as environment policy. This
eligibility finding does not demonstrate secret access or a leak.

* **Change** — keep selected branches and tags. Delete only the branch
  `refs/pull/*/merge`. Retain the exact `main` branch and no tag rule.
  Leave reviewers, bypass, variables and credentials untouched. The
  [branch policy API](https://docs.github.com/en/rest/deployments/branch-policies)
  identifies the individual rule to remove.
* **Verify** — read back the sole branch entry. Only the main handoff job
  requests the environment, after preparation and only in enabled deploy
  or maintenance mode. Verify PR checks have no deployment job or environment
  request. Never probe with the production secret. Check actual admission at
  the next separately approved main deployment.
* **Rollback** — after authorization, add a branch rule with the exact old
  pattern, then compare name and type to the snapshot. Its ID can change.
  This restores the wider eligibility. If a legitimate main release is
  blocked, check its ref, enable flag, manifest and environment first.
* **Alternative** — keeping both rules preserves PR eligibility without a
  current consumer. A separate credential-free test environment can serve
  future rehearsal needs.

## 2. Require one PR check before normal merges

**Recommend the non-strict rule after the new PR-only name is in use.**
[Main ruleset 27599510](https://github.com/dock108dev/predict/rules/27599510)
is active for the default branch. It requires a PR and one approving review,
dismisses stale approvals and blocks deletion and force pushes. It currently
requires no status checks. Repository role 5 retains always-bypass authority.
Classic protection returned 404. Preserve the existing rules, scope, actors
and merge methods. An admin's ability to bypass does not authorize its use.

[Manual Full](https://github.com/dock108dev/predict/actions/runs/51724145038)
and [PR Full](https://github.com/dock108dev/predict/actions/runs/51724151464)
both reported `CI readiness` on the same head for #149, from the same GitHub
Actions App (15368). Selecting that app alone could not distinguish them.
[Full validation](../../.github/workflows/full-validation.yml) now reserves
this name for PRs. Other runs report `Validation result`. Let older in-flight manual
comparisons finish before relying on uniqueness. A rerun of a
historical workflow can still use older job names.

In Settings → Rules → Rulesets → main, add **Require status checks to pass**.
Select only **CI readiness** from **GitHub Actions**. Leave **Require branches
to be up to date before merging** off. The [rule fragment](https://docs.github.com/en/rest/repos/rules)
below matches version 63793865. Do not replace the entire ruleset with it.

```json
{
  "type": "required_status_checks",
  "parameters": {
    "strict_required_status_checks_policy": false,
    "do_not_enforce_on_create": false,
    "required_status_checks": [
      {"context": "CI readiness", "integration_id": 15368}
    ]
  }
}
```

| Situation | Expected effect and verification |
| --- | --- |
| Current PR | Check the latest head in the merge box and list check runs. Expect one current PR readiness job from App 15368. Follow its link to verify the tested merge, both parents, artifact, attempt and requested coverage. |
| Failure, missing check, supersession | A failed or pending gate prevents an ordinary merge. A cancelled older run cannot qualify a newer revision. The gate runs even after failed dependencies because [skipped and neutral results can count as passing](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches#require-status-checks-before-merging). Check the latest attempt explicitly. |
| Merge, squash or rebase | Main can reuse a successful same-repository proof only for the exact pushed tree and matching tested base. A verified older ancestor or empty PR association triggers fresh focused and Full validation. Ambiguous association or inconsistent evidence stops automatic release. |
| Stale base | [Non-strict](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets#require-status-checks-to-pass) allows merging after main advances. A strict rule would force branch updates and additional PR runs in exchange for testing a newer combination before merge. |
| Fork | The repository requires first-time contributor approval to run. [Fork PRs](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflows-in-forked-repositories) get a read-only token and no ordinary secrets. A successful PR check can satisfy the merge rule. The release verifier rejects an associated cross-repository proof. Use a reviewed same-repository PR for ordinary automatic release. |
| Bypass | The existing actor can still bypass the PR rule. Main CI independently qualifies or refuses the revision. A required job name and App cannot guarantee the contents of an editable workflow. Review workflow changes and preserve the independent release verifier. |

**Validation and reversal.** Read back the added rule and compare the other
rules and bypass list to the snapshot. Observe passing and failing ordinary
PRs without issuing a merge or bypass as a test. If unavailable or ambiguous,
remove only this added status rule with approval, then confirm original rules
and review requirements. Leaving the current settings permits normal merges
before readiness and can leave main without a qualified release. Avoid
requiring post-merge CI, optional diagnostics or individual matrix jobs.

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
