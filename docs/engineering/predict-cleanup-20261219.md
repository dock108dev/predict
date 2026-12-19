# Predict workspace cleanup — December 19, 2026

The workspace cleanup is installed on hosted web, collector, and archive at
`1b3509e0a9d6d68ae3b0491c8d483c713f62dd67`. The guarded release, signed-in
product checks, and first collector reconciliation passed. The owner can open
[Admin](https://predict.dock108.dev/admin) from the main navigation.

## Hosted acceptance

The [guarded release](https://github.com/dock108dev/predict/actions/runs/50523209815)
passed 713 portable, 219 PostgreSQL, and 111 Chromium tests, plus 69 subtests.
The exact-revision source-to-screen replay passed in 27.394 seconds. At 18:32 UTC,
all three roles were healthy on the released revision and reported the existing
schema `154_novig_paper_automation.sql`.

- Signed-in Markets showed Markets, Games, Experiments, and Admin. Games opened
  the upcoming slate, then Abilene Christian at Stetson, then saved prices for
  that occurrence, with a link back to that game.
- The signed-in Experiments ledger showed the retained Dallas at Philadelphia
  final of 108–111 for the frozen Under 224.5 Novig trade, graded Won. The
  campaign showed 15 recorded trades and 10 settled trades.
- Signed-in Admin showed Operations, Sources and storage, Trace and mapping,
  and Database. Its Database browser returned job rows from `mens_d1_job` in
  bounded primary-key order. The live failure list showed storage maintenance
  advisories. A disposable authenticated Chromium fixture covered the exact
  failed source job link and selected database row at phone and desktop widths.
- At 18:29:56 UTC, the outcome inventory held 157 pending or claimed tasks,
  with seven joining the modeled first-decision ledger at the same kickoff.
  At 18:35:50 UTC, only those seven were pending. The collector recorded 171
  explicit unbet exclusions, comprising 150 formerly pending and 21 formerly
  refused tasks. Historical final tasks stayed at 1,542. Five of the seven
  ticket-backed tasks retained prior attempt failures and remained pending.
- The pre- and post-release snapshots matched on the campaign policy
  fingerprint, dispatch permission, collection Stop state, source pauses, and
  sampled ledger counts. They contained 214 decisions, 15 frozen nominations,
  10 grades, four work records, and zero signed intents, dispatches, or fills.

The natural next result for the pending tickets was outside this check. Bounded
correction, reschedule, and one-request deduplication are covered by the
disposable SQL verification. The hosted reads did not exercise action controls.
Role, workflow, preflight, and pre/post queue and controls evidence is retained
under `.local/predict-cleanup-20261219/`.

## Acceptance continuation

The implementation reached `main` in `8cce8b38` and `ebd45603` while local
verification was in progress. The first hosted candidate failed preflight before
deployment. Its disposable SQL fixture inserted a failed job before loading the
schema, and its browser fixture tried to reopen evidence through the retired
broad history route. A follow-up run also exposed a capacity fixture that still
expected unbet outcome work. Both workflows stopped before deployment.
[Original check](https://github.com/dock108dev/predict/actions/runs/50521733486) ·
[Follow-up check](https://github.com/dock108dev/predict/actions/runs/50521830266)

The working checkout reproduced a product defect in the result queue.
Schedule discovery reset outcome work to a new kickoff before evaluating the
ticket’s frozen occurrence. The repair keeps outcome transitions in the ticket
scope, retains the original result and accounting, and checks the exact
occurrence before dispatch and write. A stale receipt or a transient no-score
response can no longer replace a newer final during a bounded correction slot.
The Games recheck also restored the
contextual return to the selected event’s saved markets and verified exact
quote bookmarks as their original snapshots rotated. Admin was rendered at
390 and 1360 px. Published guide links and the old documentation anchors
validate alongside the new Admin and Games names.

The local disposable PostgreSQL lifecycle matrix passed 154 cases and 14
subtests. The final correction and recovery delta passed 13 focused SQL cases.
The Admin SQL role checks passed 22 cases, including exact failed-job access.
The nine scoped Games browser cases, Markets Follow and signed Verify, and
the six Admin-related Chromium cases passed. The release-selected portable
checkout run passed 696 cases and 43 subtests. The package smoke installed
the wheel in a disposable environment and opened the HTTP routes. The normal
local app restarted at port 8786 and returned read-ready health.

The `ea25fa02` guarded preflight also stopped before deployment. It reached two
older fixtures that expected unsolicited score jobs and the former Settings
navigation label. The follow-up establishes an actual ticket in the result
fixtures and verifies the new Paper controls link and the legacy Settings
bookmark. Campaign and result queue checks passed all 20 cases, the Novig and
Admin browser selection passed seven cases, and 14 remaining browser journeys
passed including the source-to-screen replay.
[Guarded preflight evidence](https://github.com/dock108dev/predict/actions/runs/50522493220)

Fresh hosted readback before rollout found healthy web, collector and archive
on `b8db3438` and schema 154. The comparable outcome inventory at 18:13 UTC
found 157 pending or claimed tasks, of which seven joined to a modeled trade on
the same schedule. The comparison covers the first-decision ledger. The
acceptance evidence is under `.local/predict-cleanup-20261219/`.

## Entry and preserved authority

- Checkout HEAD: `b8db3438739a46275ce33d8a1ef2ad2e07b5041f`, branch `main`.
  Existing documentation changes and untracked engineering notes were preserved.
- The retained hosted deployment receipt identified that same revision for web,
  collector and archive. The first executor could not refresh it over SSH.
- An authenticated hosted browser read confirmed the running Win $25 campaign:
  Novig only, minimum EV 3%, one trade per game, fees included, December 22 at
  6:27 PM Eastern cutoff; Paper orders Active and Live Disarmed. The saved
  campaign ID is `2a43aff6ce9bd211f49e94174809a0860a7dacd081c9dbb3f506b8df4617c218`.
  This was an entry observation of the installed baseline, not verification of
  the changed interface.
- No campaign, T−10 rule, quote authority, Paper activation, collection Stop,
  source pause, credit limit, account window, reservation, hold or historical
  export was changed during this work. The first executor stopped before the
  startup and delivery checks. The continuation completed them above.

## Integrated behavior

Games retains upcoming game search, filters, comparisons and contextual saved
prices. Game scores and broad Market history navigation are removed. Watchlist's
page, module, save actions and navigation are removed; browser-stored entries are
left intact. Follow remains. The normal web supervisor no longer starts the
broad history publisher; retained readers remain for exact evidence.

Admin is the navigation entry for Operations, Sources and storage, Trace and
mapping, and Database. Collection Stop and Paper Stop are visibly distinct.
Theme/time zone are in compact Preferences; the fee switch retains its existing
calculation API and confirmed-state behavior. Failed source jobs link to their
exact database record through allowlisted primary keys, with the original
read-only permissions, bounded responses and query limits.

| Evidence or old bookmark | Current path |
| --- | --- |
| Upcoming game and comparisons | `/games` |
| Contextual saved prices | Game's Saved prices link, retaining provider event/start and return filters |
| Saved EV, Saved fair and original quote export | Exact market/pull/offer/revision inspector |
| Markets Verify and Follow | Markets quote actions |
| Ticket result, grade and source | Experiments ledger / View math / Result and grade evidence; exact original result receipt when retained |
| `/watchlist` | Markets |
| General Games scores bookmark | Experiments |
| General Games history bookmark | Upcoming Games, stripping retired history-only filters |
| General capture-attempt bookmark | Admin Sources |
| `/settings#execution`, `#collection`, `#storage`, `#preferences` | Admin operations with the fragment retained and relevant disclosure opened |
| Database | `/admin?section=database`; exact failed-job links include a bounded `key` |

## Prospective outcome scope

| Path | Before | After |
| --- | --- | --- |
| Scheduled SGO outcomes | Every discovered game | Durable modeled experiment tickets and supported signed Novig Paper execution tickets |
| Multiple tickets/campaigns | Game queue shared, but unbet games also queued | One bounded outcome job per eligible provider occurrence; duplicate tickets do not multiply requests |
| Ordinary mixed SGO receipts | Broad normalized scores/outcomes | Exact ticket event ID, frozen kickoff, league and participant roles; unbet score fields omitted, original receipt and lifecycle/odds retained |
| Men's D1 results/detail requests | General scheduled slate work | Only slates with a verified ticket occurrence; returned records checked against exact schedule/roles; unbet scores also stripped from schedule responses |
| Existing unbet jobs | Could claim/dispatch/recover | Explicit exclusion at reconciliation and adjacent dispatch guards; existing accounting/holds retained |
| Corrections | Paid work stopped at first final | Remaining existing bounded slots retained; ordinary matching corrections remain admissible; frozen tickets unchanged |

The passing disposable SQL fixture asserts two campaigns for one bet occurrence produce
one job and one paid exact-event request, with zero paid requests and zero new
outcome records for the unbet occurrence, followed by a corrected grade with the
original ticket payload unchanged. It also covers an unbet ID sharing the same
participants/kickoff, rescheduling, cancellation and legacy job recovery.

For a rescheduled ticket, SGO's event-ID request cannot constrain the provider to
its superseded kickoff. That ticket's automatic request is excluded with
`ticket_frozen_provider_occurrence_does_not_match_current_schedule`; its original
provider event, kickoff, retained grade and result path stay on the ticket. A
later ordinary receipt matching the original frozen occurrence can still provide
or correct evidence. Men's D1 requests require a retained unambiguous source
schedule/participant mapping; missing or ambiguous mappings do not authorize a
slate request. Sporting grades remain separate from signed fills/venue settlement. A signed web
dispatch commits its durable dispatch evidence as the collector handoff; under
the existing role boundary, the collector creates the task on its next turn.
Unsigned local intents and known no-send responses do not qualify on their own.

## Original executor verification and blockers

The detailed command outputs are retained under `.local/cleanup-20261219/`.
The integrated focused run passed 100 tests with 7 SQL-dependent cases skipped.
Selector regressions passed 161 tests plus 19 subtests. The collection specialist’s
focused source/grading run passed 117 tests plus 7 subtests (5 SQL cases skipped);
these selections overlap and are not a unique-test total. Passing checks also include
Ruff lint, changed-file formatting, JavaScript/Python syntax,
module-graph validation (8 pages, 72 registered dependencies), package wheel
contents and `git diff --check`. The package contains the new Admin/result modules
and omits Watchlist. Independent review covered Admin permissions/record lookup
and frozen-occurrence grading, disputes, corrections and actual/expected population.

The original environment blocked the following checks at its handoff. The
continuation completed the release acceptance above:

- Disposable PostgreSQL 16: `initdb` fails at `shmget` with Operation not permitted,
  before any SQL test executes. Ordinary SQL fixtures were not used or modified.
- Browser regressions at phone and desktop widths: Chromium fails at
  `MachPortRendezvous` / `bootstrap_check_in` with Permission denied; local HTTP
  test servers also fail at `socket.bind` with Operation not permitted.
- Guarded delivery: Git staging fails creating `.git/index.lock` with Operation
  not permitted. SSH is denied, hostname lookup fails, and `gh auth status`
  reports an invalid token. No commit, push, deployment or post-release installed
  revision verification occurred.
- The documentation check currently fails on the pre-existing maintained-guide
  link from `docs/design/redesign-delivery.md` to the local engineering queue.
  Existing user edits were not removed to make that check pass. The broad format
  check also finds four untouched baseline files; changed formatted files pass.

At that checkpoint, the exact last verified installed revision was the supplied
baseline `b8db3438739a46275ce33d8a1ef2ad2e07b5041f`. See the acceptance continuation
above for the later verification and release.
