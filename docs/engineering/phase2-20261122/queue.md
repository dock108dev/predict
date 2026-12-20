# Phase 2 completion and deferred backlog

The [Predict redesign delivery tracker](../../design/redesign-delivery.md) records the Markets, Games and quantitative research assignment. This queue retains the operational pipeline and release history.

Paths under `.local/` and `test-results/` refer to evidence retained in the
original checkout. Use the linked release or workflow for hosted records.

## December 19 — Novig freshness, exact Verify, and Paper readiness

The [guarded release](https://github.com/dock108dev/predict/actions/runs/50545932955)
installed `0c9c2f73f0bcb4e91aeb56af801094fa5028747a` on healthy hosted web,
collector, and archive roles at schema 154. The baseline was
`a54eae8658994f2d93ea786e6f7421395248d5d0`. Its watch covered 137 exact
revisions. All 14 witnessed T−10 occurrences assessed an expired or missing
Novig book and zero qualified.

Markets applies both book and sportsbook deadlines before ranking, counting,
and New +EV. Open browsers remove expired authority with their local clock,
including on delayed and 304 responses. Upcoming shows saved odds and EV
with labels, and comparable alternate lines remain visible. Verify opens the
displayed revision. If evidence was pruned, Verify reports it unavailable and
offers a separate server-resolved Verify latest quote action.

Provider fetches already had separate workers. A shared publication advisory
lock was held across a Polymarket inventory read. A recurring sample identified
that holder, and the read now runs outside the short publication fence with an
exact witness recheck at write. In a separate Sacramento State–Fresno State
Under 165.5 trace, HTTP took 126 ms, settled SportsGameOdds admission took
13.419 s, and the publication lock took 4.741 ms. The revision committed
11.506 s after book expiry. Due Novig main books now wait before starting
HTTP if that paid turn is active and pass queued catalog work at the next
publication boundary. The T−10 trail records actual Win $25 attempts and
commits. A PostgreSQL 40001 in the optional trail write was isolated to a
savepoint after an observed rollback of useful quote work.

Signed Paper verifies exact kickoff, ordered participants, reciprocal outcomes,
line and settlement before bounding full-size cash, price, fees and net-win EV.
The witnessed college aliases pass with schedule and signed catalog evidence.
The Morehead control follows the existing identity path. A disposable signed
fixture sent once and reconciled a $25.03788 net win. Wrong selection,
insufficient depth, and worse economics produced zero sends. The +3% after-fee
floor and existing adverse-price and risk controls govern the decision.

The guarded release passed 529 portable, 121 PostgreSQL, and 88 Chromium
results including subtests, plus the exact source-to-screen replay. The
five-second clock fixture on the installed revision observed commit with
4.584 s remaining, rendered the same revision in Markets and Games, and
recorded the Win $25 decision read at 4.150 s remaining. Signed-in Verify and
the phone Games source export
reopened the same exact Colorado–Purdue Under 139.5 revision. Paper confirmed
the selection and its 56¢ full-size limit exceeded the saved 50.5¢ ask.

The first two observed waves were transitional. The 4:20 p.m. ET wave opened
before the first candidate collector started and sampled nine occurrences.
Eight had an accepted book, three had an offer-commit witness, and zero had
both inputs current for Win $25. The 4:23 wave had one occurrence with no
linked Novig head and no book attempt. Neither wave reached Paper.

The 4:50 p.m. ET wave on `9d41a09f` observed all six scheduled occurrences.
Seattle–Philadelphia reached the exact decision read with 1.420 s on the
book and current sportsbook references. Its −1.36% recorded after-fee EV
was below the floor. The other five lacked a current decision-ready quote.
Across the wave, three had accepted books and two had no retained book
selection. The remaining Nicholls–Incarnate Word plan recorded settled
admission and turn cutoffs.
All six closed without a qualifier or Paper work.

The 4:50 wave also caught a native transaction still holding its advisory key
about 12 s after enqueueing the exact quote notice inside the transaction. The
follow-up commits exact quotes before separately running routine prune and
identity maintenance. A separate PostgreSQL connection could observe the exact
quote and notice while identity work was still pending. The workload still
has a shared paid SportsGameOdds path. One settled NFL receipt affected 2,392
native offers, spent 22.487 s in inline revaluation and deferred at the
existing snapshot cap. Its archive staging took 0.355 s and its sportsbook
receipt committed.

The fully covered 5:20 p.m. ET wave on `0c9c2f73` finished with three scheduled,
three observed, three read with both Production clocks current, and zero
qualified after revalidation. All three had accepted book attempts and
commits. The Paper identity, economics, and signed order stages were unreached.
Colorado–Purdue Over 139.5 was +5.83% after fees and read with 1.858 s of book
life. The authority recheck found the shared current-input writer busy.
Stephen F. Austin–UT Rio Grande Valley Over 143.5 was −2.54%, and the later
current Old Dominion–South Alabama Over 131.5 was −3.19%. Two games closed
with `pregame_game_invalidated` after valid earlier reads. The third closed
without a trade at its decision deadline. Paid reference revaluation and
already active current-input transactions remain the observed operating limits.

The before and after hosted checks matched the campaign policy, Collection
and Paper controls, source pauses, quota configuration and holds, and the
243 original window decisions, 15 prior frozen nominations, and 10 grades.
Natural observation added window decisions and created zero Paper intents.

The baseline evidence is under `.local/novig-live-hour-20261219/`. Exact
release receipts, retained traces, signed-in verification, and the natural
funnels are in `.local/novig-reliable-20261219/closeout.md`.

### Three-hour watch and Novig API research

Two of 20 full-window games reached Win $25 with both inputs current,
against zero witnessed of 14 in the original baseline. The Xavier
+264 candidate failed the 16 KiB decision-audit check and stopped the
dispatcher. Seventeen of the 18 later full-window games still committed a
timely Novig book. Their sportsbook status at decision time is unknown.
The dispatcher remained failed at the 10:06 p.m. ET hosted recheck on
`0c9c2f73`. [Watch and exact traces](../../../.local/novig-watch-three-hours-20261219/report.md)

Open engineering is to contain decision audit failures per occurrence
and give exact Novig books a short independent commit. The research
supports a read-only signed Production book stream for pregame, with
exact REST reconciliation and fallback. The dedicated hosted read key
is absent. Local replays also reproduced rejection of the documented
book snapshot and partial-fill update by the existing in-play parser.
SportsGameOdds stays on the existing cadence.
[API research, protocol evidence, and engineering sequence](../../../.local/novig-api-research-20261219/report.md)

### Active assignment — Win $25 recovery and independent Novig quotes

Lead owns integration on the existing `main` checkout. Restore and verify
Win $25 through the guarded release first. Isolate a deterministic audit
capacity failure to its occurrence, preserve atomic decision and intent
evidence, and prove that the next eligible occurrence is still assessed.
The 10:13 p.m. ET hosted recheck confirmed the same `23514` failure at
`0c9c2f73`, while collector and grading health continued.

Give Novig a deadline-aware collector and a short exact-market commit.
Keep the SportsGameOdds 15-minute schedule and paid admission accounting.
Qualify signed read-only pregame streaming in shadow against exact REST
books before considering it for quote authority. The key and hosted
provider access are separate from dispatcher recovery and the REST
publication repair. Finish with signed-in Markets, Games and Verify,
an exact Win $25 trace, and a stage-by-stage natural occurrence funnel
when a slate is available.

### Original recovery handoff

The dispatcher containment is preserved separately in
`.local/novig-recovery-20261219/dispatcher-containment.patch`. Git, hosted
SSH, GitHub authentication, and disposable PostgreSQL access were blocked
during the original handoff.

Signed-in hosted Admin at 10:19 p.m. ET still showed the decision worker
stopped, due/committed 9/0, and its last decision check at 6:26:32 p.m.
Collection and grading continued separately. Read-only exact Verify opened
the saved Ottawa–Chicago Over 5.5 revision `04f4399f63d3`; Production was
53¢ and signed Paper 53.5¢, with the same selection confirmed and a higher
Paper limit. These are baseline observations, not post-release acceptance.

The original implementation included large-audit storage, independent Novig
publication and their exact input fences. The combined focused
portable run passed 327 tests and 16 subtests, excluding 14 database-backed
cases; the quote/selector run passed 149 (overlapping counts). Lint passes
across all 27 changed Python files. The independent
first-repair patch passes `git apply --check --cached` against the baseline
index and includes the required role grant and SQL routing.
At the 10:30 p.m. ET signed-in recheck, the dispatcher was still stopped with
its last check unchanged; recent due counts had fallen to zero as windows closed.

The dedicated local Production
stream read key is unavailable; live account limits, exact stream-versus-REST
comparisons and a real reconnect remain unverified. REST remains authority,
and no SportsGameOdds schedule configuration has been changed.
[Recovery evidence and blockers](../novig-recovery-20261219.md) ·
[Stream fixtures and qualification gap](../novig-stream-shadow-20261219.md)

### Combined guarded candidate

The owner pushed `f11e55f2` and approved releasing the verified bundle
together. Its initial CI stopped before deployment. Follow-up checks
reproduced and addressed the collector's reference-lock permission error,
an exact-publication serialization race, and delayed or misattributed
sportsbook revaluation evidence. PostgreSQL and signed-in browser fixtures
proved dispatcher recovery isolation, a full-size Paper reconciliation,
and exact Novig and SportsGameOdds source-to-screen delivery. The guarded
release must verify the exact installed revision and advancing Win $25
checks independently of collector and grading health.
[Candidate repair and verification](../novig-recovery-20261219.md)

## December 19 — Workspace cleanup assignment

Released on `1b3509e0a9d6d68ae3b0491c8d483c713f62dd67`, verified healthy on
hosted web, collector, and archive at schema 154. Games lost its score and
broad history views, and Watchlist was retired. Upcoming games, market
comparisons, Markets Verify, Follow, and exact evidence links remain available.
Admin is the entry for operations, data flow, reconciliation, and read-only
database tools.

The automatic score target is an exact occurrence supported by a durable
experiment ticket. During release, pending or claimed work dropped from 157
tasks to the seven tied to modeled trades at the same kickoff. Historical
finals and sampled campaign controls and counts were preserved. Signed-in
verification covered exact saved game prices, a frozen trade’s grade, Admin,
and bounded job reads from the hosted database. Disposable SQL and browser
fixtures covered reschedules, result corrections, and the exact failed-job link.
[Guarded release](https://github.com/dock108dev/predict/actions/runs/50523209815) ·
[Closeout and evidence](../predict-cleanup-20261219.md#hosted-acceptance) ·
[Product scope](../../design/redesign-delivery.md#december-19--workspace-cleanup-assignment)

### Admin overview follow-up

The signed-in source audit found retired The Odds API accounting displayed
beside active SportsGameOdds usage and repeated storage advisory rows in the
default failure view. During the audit, scheduled sportsbook collection and due
captures had runway, while optional saves were limited and 67 market captures
awaited export. CollegeBasketballData completed a Men’s D1 job at 18:31 UTC.

The overview shows Collection, Novig Paper, and up to three distinct issues.
The log groups repeated issue types and preserves exact request links. Source
jobs, storage, mapping, and retired balance evidence are available on demand.
Archive, result collection, accounting limits, and owner controls retain their
existing runtime behavior.

The [guarded release](https://github.com/dock108dev/predict/actions/runs/50525878146)
installed `a54eae8658994f2d93ea786e6f7421395248d5d0` on healthy web, collector,
and archive roles at schema 154. CI passed 377 portable, 2 PostgreSQL, and 30
Chromium tests, including the source-to-screen replay. The signed-in overview
showed Collection running, Novig Paper active, and one current maintenance
notice. Storage's live drill-down showed headroom for scheduled intake, due
captures, and optional saves at that read, with 55 captures awaiting export.
Usage showed the active SportsGameOdds account. Browser evidence and release
receipts are in `.local/admin-simplification/`.

## December 19 — On-demand Markets Verify

The Markets Verify UI opens exact Novig comparisons for any displayed EV.
Hosted web, collector and archive were healthy on `b8db3438`. The live
Utah–Edmonton Under 6.5 result showed both books and the higher Paper
full-size limit. Normal-flow browser coverage passed positive, true zero
and negative inputs on desktop and phone with zero order sends.
[Guarded release](https://github.com/dock108dev/predict/actions/runs/50512679490) ·
[Hosted check and evidence](../novig-one-quote-20261219.md#verify-from-markets)

## December 19 — Shared Novig Production quote and Paper execution fence

The operating flow separates the observed Novig quote from its finite
execution authority. A qualifying Win $25 decision retains the exact book,
selected reference and other qualifying SGO pairs, approved effective
price, fees and quantity. Paper compares its own full-size economics
against the frozen limit and records signed execution or a reasoned skip.
Zero adverse price movement applies under the existing unset allowance.
The guarded workflow first installed the quote-to-order flow at `46fd49da`.
The read-only verifier update `fdda4cb0b3f85bc6093dc893eb4fe1b61a808d0c`
is on hosted web, collector and archive at schema 154. Pre-release
campaign, decision, grade and risk fingerprints matched after deployment.
The same exact quote can now be checked on demand from Markets at any EV.
The live read-only sample retained positive, negative, rounded-zero and
unavailable evidence without creating a campaign record.
[Guarded quote delivery](https://github.com/dock108dev/predict/actions/runs/50506576434) ·
[Guarded verifier delivery](https://github.com/dock108dev/predict/actions/runs/50510666931)
[Trace, evidence and role state](../novig-one-quote-20261219.md)

## December 19 — Quote-to-order parity review

The full Win $25 cohort reused the original venue-book observation in all
15 follow-up replays. Fourteen decisions were past the original receipt
deadline, and two direct sportsbook comparisons yielded one threshold
reversal. Current exact Novig samples separate shared-app revision
agreement, Production size changes, an independent Paper price difference
and an unresolved cross-environment team alias. The dashboard's verified
EV nominates a Win $25 trade. Paper preflight checks the same selection
at a $25 net-win size using the campaign's EV floor and a bounded
adverse price change from the dashboard. Record the dashboard and Paper
EV for every disposition. Existing Paper automation remains active at
the owner's direction.

A same-morning cohort found that all three exact historical Paper
preflights flipped negative before fees. Fresh paired reads found higher
Paper asks in 22 of 22 usable comparisons. The price-band follow-up found
wider Paper spreads in all 14 two-sided pairs. The working ask also
differed from fresh Production on 6 of the first 24 checks. Capture all
future nominations prospectively to measure the rate in the final ten
minutes and distinguish Production freshness, reference and Paper
execution effects.
[Audit and proposed permanent design](../novig-quote-to-order-parity-20261219.md)

## December 18 — Automatic Novig Paper orders for Win $25

The collector commits a Paper work item with each new qualifying Win $25
ticket after activation. The web role verifies the exact Paper contract and
full-size cost, uses the existing signed order ledger to claim one FOK send,
and publishes signed execution evidence alongside the modeled trade in
Experiments. Settings provides campaign activation and Stop. Existing
December 22 cutoff, frozen evidence, and Novig Live controls govern as before.

Revision `20fe74be168306850a1f219b5721c98a7fb0b070` is running on
local web at port 8786 and on hosted web, collector and archive under schema
154. Hosted activation was December 18 at 5:01:01.407780 p.m. Eastern. The
original December 22 cutoff is 6:27:10.592577 p.m. Eastern. The first
qualifying hosted ticket was Alabama State +9.5 and recorded a terminal
Paper skip. Corrected revision `b2699ef0a28505047ea540efbe409314ddeda552`
resolved that exact Paper outcome on the retained catalog and book, where
the order had zero eligible depth. The running correction then resolved
Weber State–UC Santa Barbara Under 149.5 and skipped at the Paper EV gate.
The running worker also verified Iowa State–Missouri State Under 134.5 and
skipped at the Paper EV gate. At 9:37 p.m. Eastern all three qualifying
tickets had terminal skips, with zero sends, fills, and unresolved attempts.

[Assignment, implementation, and verification](../novig-paper-execution-20261218.md)

## December 18 — Pregame game matching assignment

The baseline `d37445a4f1dfca6a08bdcfb2ad1e99e42e178c45` reproduced
six Cincinnati–Alabama rows and two Colorado State–Nevada rows. Integrated
local candidate `723d98963e95d37ec2d2aced9f80ebcd875f12ff` reduced both
to one and preserved the original offer IDs. Schema 153 adds durable
event-scoped identity work. Catalog subject-role evidence, new alias policy
and a corrected schedule can re-evaluate stored active offers without a new
quote. Exact book clocks and immutable paper evidence survive the update.

The pregame census examined 53 retained SportsGameOdds frames and 264
later-retained native source event/start records. Two false splits were
confirmed among the four reviewed games. The original-clock sportsbook
replay resolved 332 of 356 Cincinnati offer references. Missing original
native book revisions limit the count of fully eligible historical valuations.
The later, separately timed, retained-book replay modeled 291 of 356 at
the $25 budget with venue fees enabled.

Local web at `127.0.0.1:8786` serves the revised checkout on the existing
owner database. The collector remains inactive under the hosted acquisition
owner marker and disposable PostgreSQL 16 qualified the collection and
publication flow. Exact-candidate preflight passed 721 portable, 197
PostgreSQL and 73 Chromium cases, including signed-in source-to-screen. Hosted web, collector and archive remained healthy on
`71e1a2f61fa4d1e57b0a1a56b24a174ef6dcc30c`.
[Plan, independent valuation check, evidence and reproduction](../pregame-occurrence-matching-20261218.md)

The owner’s 6:30 p.m. NCAAB screenshot reproduced two Binghamton–Niagara
and five New Haven–Stony Brook entries on the hosted revision. The prior
local candidate replay produced one and three. Local follow-up
`0bc966716fa9e6868a4c4f68ebed4024ee245d93` produces one entry per matchup
in Games and Markets and is running on port 8786. The New Haven replay
preserves the exact 6:30 and 6:31 Novig source observations and the 6:31
SportsGameOdds anchor. Correction without a reprice recovered the exact
Novig reference in the controlled SQL replay. The 498-head retained
reference census, old-link browser checks, and before/after runtime evidence
are in the plan. Hosted release authorization is separate.
[Screenshot follow-up](../pregame-occurrence-matching-20261218.md#follow-up-on-the-630-pm-ncaab-slate)

Owner-authorized hosted deployment completed at 3:50 p.m. Eastern on
December 18 at `0bc966716fa9e6868a4c4f68ebed4024ee245d93`. Web, collector
and archive are healthy on the checked images. Migrations 152 and 153
applied after a retained backup. Hosted Games and Markets each showed one
Colorado State–Nevada, one Binghamton–Niagara and one New Haven–Stony
Brook. The active paper configurations, 444 frozen decisions and 20
grades matched their pre-release fingerprints. The archived replay remains
the pregame witness for Cincinnati–Alabama.
[Hosted closeout](../pregame-occurrence-matching-20261218.md#authorized-hosted-release) · [Deploy workflow](https://github.com/dock108dev/predict/actions/runs/50382434991/attempts/3)


## December 16 — NFL EV and recurring Polymarket REST notice

The installed revision was `e65e786061383efdc333513d4105ae75fdcd1749`.
At 10:53 p.m. Eastern, the normal NFL worktable projected EV on 9 of the
first 50 Polymarket US offers. Its unfiltered page ranked 50 valued Kalshi
and Novig offers first. At the reported 10:45:41 clock, five Polymarket US
REST reads succeeded before a Coppin State–Liberty alternate spread returned
429. The next REST success arrived 11.96 seconds later, and the stream
continued independently. The Markets warning was reacting to the scheduled
status poll, while the underlying collection ran independently.

Revision `71e1a2f61fa4d1e57b0a1a56b24a174ef6dcc30c` preserves
routine retry timing in Collection. Markets raises a provider-wait warning
for an unresolved interruption, and exact offer verification retains its
own evidence clock. Ordinary REST fallback reuses the existing 500 ms
Polymarket spacing. The replay exercised all six slots, honored Retry-After,
and let a protected checkpoint dispatch after ordinary queuing stopped.

Fresh Kalshi and Polymarket US books for the distant 49ers–Chargers game
still had expired independent market terms. The existing identity owner
now reserves a sparse turn for known distant offers when protected and
urgent near-game work allows it. Active near-game Polymarket subscriptions
keep their earlier priority. The same-level PostgreSQL replay renewed
the terms using a catalog response, committed the new exact book,
preserved the Original, and passed through genuine expiry. Novig retains
its separate exact source clock.

Polymarket also returned a valid 49.5¢ best ask with a 99.5¢ ask beyond the
reviewed 99¢ execution ceiling. The valuation excludes that worse tail from
modeled fills and preserves the receipt. Replaying 91 affected NFL spread
and total snapshots recovered 91 modeled stake EVs at their recorded clocks
and supported the posted-profit target on 79. Missing exact sportsbook
references, unresolved tie cashflows, and inadequate depth still limit
individual offers. Exact-revision affected preflight passed 71 Chromium,
110 PostgreSQL 16, and 637 portable checks. The rebuilt-role system replay
passed on the same revision, and the existing local app restarted healthy
on port 8786.

[Hosted working projection](../../../.local/nfl-ev-20261216/worktable-venues.json) ·
[Retained pricing replay](../../../.local/nfl-ev-20261216/pmus-tail-replay.json) ·
[Exact identity replay](../../../.local/current-nfl-ev-20261216/identity-sql/junit.xml) ·
[REST and checkpoint tests](../../../test-results/predict-nfl-ev-20261216/pmus/) ·
[Chromium retry notice check](../../../test-results/quote-retry-notice-20261216/junit.xml) ·
[Affected preflight](../../../test-results/fast-browser/1797479728379686000/metrics.json) ·
[Built-role replay](../../../test-results/predict-nfl-ev-20261216/built-final/system/system-replay.json)

The authorized guarded release installed that revision on web, collector,
and archive by 11:10 p.m. Eastern. Hosted candidate evidence passed 71
Chromium, 110 PostgreSQL 16, and 848 portable checks. The required
source-to-screen case passed in 21.566 seconds on the exact revision.
All three installed image digests matched the deployment receipt.

The signed-in Polymarket NFL first page went from 4 of 50 rows with numeric
recorded EV before rollout to 50 of 50 after a full refresh. Every sampled
refresh through 11:40:34 p.m. showed 50 of 50 and no Markets retry notice.
The watch began with the first post-deploy refresh at 11:10:21 p.m.
Collection showed an actual provider retry at 11:13:23 p.m. while Markets
stayed clear. Stream confirmations continued and dispatch stayed enabled
with no Stop or source pauses. PostgreSQL and all three role images were
healthy at the endpoint.

The endpoint NFL Polymarket working set had 50 modeled offers at the
default $25 size, compared with four before deployment. Fresh
Polymarket NFL venue receipts fed 60 committed revisions in the endpoint
query. A fresh Under 47.5 book arrived at 11:34:13.493 p.m., committed
at 11:34:13.729 p.m., and its exact revision showed −4.70% recorded EV in
Chromium. The next NFL kickoff was 49ers–Chargers on Thursday at
8:15 p.m. Eastern. These are upcoming-market observations. At the endpoint,
the Polymarket NFL heads needed fresh execution terms even though the
recorded EV remained visible.
[Guarded release](https://github.com/dock108dev/predict/actions/runs/49972643476) ·
[Hosted candidate evidence](../../../.local/nfl-hosted-20261216/ci/verified-candidate.json) ·
[Browser and notice evidence](../../../.local/nfl-hosted-20261216/browser-monitor.jsonl) ·
[Collector monitoring](../../../.local/nfl-hosted-20261216/lane-monitor.jsonl) ·
[Endpoint working set](../../../.local/nfl-hosted-20261216/hosted-endpoint-covers-ui-window.jsonl) ·
[Endpoint role identity](../../../.local/nfl-hosted-20261216/roles-at-end.txt)

## System replay and receipt-to-screen baseline

The audit compared `30263c7d811dba441a3df93d512bc08f248d1637` with
the browser and PostgreSQL reports from [its guarded release](https://github.com/dock108dev/predict/actions/runs/49958565749).
Work starts from `e65e786061383efdc333513d4105ae75fdcd1749`. The intervening
release added quote-lane recovery, exact freshness clocks, and a persisted
SportsGameOdds publication pointer. The replay uses that installed application
contract. The previous release's local closeout stays in the queue.
[Starting revision and checks](https://github.com/dock108dev/predict/actions/runs/49963407138)

| Owner | Milestone evidence |
| --- | --- |
| System and integration | One signed-in phone and desktop journey through separate web and collector roles on disposable PostgreSQL 16. Exact reprice, online web replacement, withdrawal, dated Original, once-only fixture accounting, and stale-revision detection while HTTP stays healthy. |
| Performance | Two fresh ordinary runs and two fresh busy-slate runs of the same scenario. Retained stage clocks and exact in-viewport observations for Dashboard and Follow, with unavailable and superseded samples reported. |
| CI and release | Affected candidate selection and required evidence tied to the revision. The same replay under the existing manual built-role rehearsal and an opt-in hosted benchmark. |
| Lead | Integrate fixture and built-role adapters, keep production state outside the test, run the scoped verification and retain reproducible artifacts. |

Correctness gates this milestone. The owner's two repetitions per profile give
a controlled variability baseline. The existing 3–5-second typical and
10-second p95 reference is advisory. A run can finish once the exact provider
receipt, SQL commit, and correct rendered state are accounted for on each
surface, or stop early on the first conclusive invariant failure with evidence.

### Local verification and closeout

The integrated revision is `5105192388f31f18e9570bedbd02a9c6802ba32a`. The
disposable PostgreSQL 16 and signed-in Chromium case matched every accepted
SportsGameOdds receipt to the exact published offer and rendered revision.
The FanDuel reprice moved the 30¢ offer from +66.67% to +54.87% EV. The same
tab recovered after web replacement with the collector identity intact.
Withdrawal cleared current EV, both Original exports matched the saved bytes,
and passive reads dispatched zero event requests. Two intended event
requests were charged one fixture object each. An earlier genuine revision
was rejected even though the page, Dashboard response, and health returned 200.

The local affected candidate path passed one system browser case, 69
PostgreSQL checks and 234 portable checks. The new case took 17.127 seconds
and its full browser lane took 18.748 seconds. Total candidate preflight was
73.98 seconds with SQL and portable checks running in parallel. These are
candidate costs measured separately from release preparation. A
SportsGameOdds usage change selected the case and a docs-only change skipped
it. Missing, skipped, failed, and wrong-revision evidence was rejected.
Eight targeted SQL checks and 316 CI tests also passed, with the existing
Linux-only CI test skipped on macOS.
[Candidate metrics](../../../test-results/fast-browser/1797478757602520000/metrics.json) ·
[CI and routing evidence](../../../test-results/predict-system-20261216/ci/) ·
[Targeted SQL](../../../test-results/predict-system-20261216/targeted-sql/junit.xml)

The built-role Compose rehearsal passed in 97.27 seconds with the exact
revision tagged on all three built images. It passed the existing split-role,
backup and rollback checks and the same signed-in replay through the built
web and collector. The disposable roles and volumes were cleaned up.
[Built-role replay](../../../test-results/predict-system-20261216/built/system/system-replay.json) ·
[Image revisions](../../../test-results/predict-system-20261216/built/image-revisions.txt) ·
[Rehearsal log](../../../test-results/predict-system-20261216/built/smoke.log)

Two fresh runs per profile yielded eight distinct receipts and 16 exact
phone viewport observations across Dashboard and Follow. No observations
were missing, superseded, or later than ten seconds. Dashboard median and
maximum were 4.317 and 4.705 seconds ordinary, and 4.262 and 4.486 seconds
busy. Follow median and maximum were 0.286 and 0.304 seconds ordinary, and
0.250 and 0.252 seconds busy. The busy profile raised median writer wait
from 0.7 to 21.9 ms. Dashboard visibility spent most of its time after the
commit. A p95 estimate requires more than the four observations per surface
and profile collected here.
The timed runner fingerprint includes the pre-existing queue edits only.
[Benchmark summary and workload](../../../test-results/predict-system-20261216/benchmark/summary.md) ·
[Raw samples and runner](../../../test-results/predict-system-20261216/benchmark/)

The following NFL repair release included this system case. Hosted candidate
preflight retained a passing exact-revision replay in its
`personal-browser-*` evidence for `71e1a2f61fa4d1e57b0a1a56b24a174ef6dcc30c`.
The hosted benchmark and Compose options remain available in Full validation.
An installed latency percentile still requires a sufficient ordinary-traffic
sample. [Hosted candidate evidence](../../../.local/nfl-hosted-20261216/ci/verified-candidate.json)

## December 16 — Automatic quote feed recovery

Local `main`, remote `main`, and hosted web, collector and archive started at
`30263c7d811dba441a3df93d512bc08f248d1637`. All four services were healthy at
9:40 PM Eastern. PostgreSQL was on `151_execution_framework.sql`, with
dispatch enabled, no Stop or source pauses, and 3,955,481,623 database bytes.
SportsGameOdds admission was ready at 9:42 PM. The operating cap remained
300 returned event objects per 15 minutes and 16,800 per operating day.
The current ordinary pacing plan allowed 3,052 objects for the day, with
2,500 used. The next protected T−10 capture was due at 9:50 PM with a
9:51 PM deadline, followed by 10:20–10:21 PM Eastern. Recheck before rollout.
[Baseline release](https://github.com/dock108dev/predict/actions/runs/49958565749)

| Owner | Acceptance evidence |
| --- | --- |
| Native collection and async transport | Replay a stuck REST pool, prove one eligible venue rotation and ordinary publication, and verify Polymarket US stream continuity, six REST slots, overlapping readers, and the reconnect controls. |
| Data runtime and PostgreSQL | Join SportsGameOdds dispatch, response, retained receipt, settlement and working revision. Prove publication recovery under commit failure, retry and restart, with one paid dispatch and one settlement. |
| Markets and owner diagnostics | Show separate quote confirmation and board clocks. Keep last-known price and recorded EV inspectable. Verify automatic catch-up and exact evidence in Markets, Games and Follow. |
| Lead and reliability verification | Independently replay the baseline; verify ordering, budget, quiet states, Stop, Pause and T−10. Run the focused portable, PostgreSQL 16 and Chromium gates, coordinate guarded rollout, and join hosted ordinary collection to signed-in rows. |

The four feed lanes report their own due, attempt, response, acceptance and
commit clocks. An interruption watermark survives service replacement. A
new board refresh or a sibling contract commit cannot clear an older quote's
interruption. Hosted verification observes ordinary turns. Failure injection
uses disposable fixtures.

| Lane | Interruption threshold and action |
| --- | --- |
| Kalshi REST and Polymarket US REST | Two eligible physically dispatched turns with no HTTP response. The ordinary turn has up to six seconds to read, two seconds between turns, and a 30-second cold-book revisit. Budget deferral, a known `Retry-After`, warm stream coverage, and an absent due market do not count. Only the affected pool can rotate. Further failures use the configured backoff and rediscovery cooldown. |
| Polymarket US stream | The exact current subscription has 16 seconds for its first image, or two maximum native turns. A missing image retains REST eligibility. A fully quiet subscription that already delivered an image keeps its existing continuity checks. Reconnection stays with the subscription owner. |
| SportsGameOdds | Scheduled turns and provider request bounds distinguish a delayed response from idle time. An accepted page awaiting SQL has a 60-second publication deadline, allowing for two bounded statements. A retry uses its original receipt, pull and lease under the configured backoff. Protected storage and T−10 keep priority. |

The baseline disposable replay produced four successive pool timeouts for
the exact contract. A new fixture client returned 32¢. The candidate's
PostgreSQL 16 replay published 25¢, held that revision through two failed
ordinary turns, then published the next ordinary 32¢ book with one Kalshi
pool replacement. Re-submitting the 25¢ receipt after the 32¢ commit left the
new Markets revision in place.
Private evidence directory (`.local/quote-recovery-20261216/`)

The Polymarket US replay used the actual stream subscription reader and REST
planner. The stream delivered through two failed REST turns. After one REST
pool change, the next turn admitted its missing-image and departing-subscription
fallbacks within the six-slot limit. The T−10 handoff replay prevented queued
ordinary requests at the physical transport. A live exact checkpoint reader
kept its cutoffs and authorized one shared request. Absent, expired and
cancelled checkpoint readers authorized zero requests.

The SportsGameOdds restart replay kept one paid dispatch and one settlement.
The replacement worker committed the indexed original and its exact reference
revision. Pause, a newly imminent capture, a requested storage interval and a
failed inspection consumed no writer retry. The original storage lease still
limits replay. Hosted observations must use the signed-in working surface and
ordinary eligible turns.

Chromium held the 25¢ fixture offer and its recorded EV open in Markets, Games
and Follow. An exact unchanged receipt cleared its stale cue. The next 32¢
revision appeared in all three without reloading, and the phone inspector kept
the original quote link.

The guarded release installed `e65e786061383efdc333513d4105ae75fdcd1749`
on web, collector and archive at 10:01 PM Eastern. All four services were
healthy. PostgreSQL remained on `151_execution_framework.sql` with dispatch
enabled, Stop off and no source pauses. Exact CI reported 821 portable,
252 PostgreSQL 16 and 78 Chromium results, including subtests. Release
preparation took 33.837 seconds against its 110-second budget.
[CI and release](https://github.com/dock108dev/predict/actions/runs/49963407138)
· [Installed images](../../../.local/quote-recovery-20261216/installed-roles.txt)

Within five minutes of collector startup, ordinary receipts had committed in
all four lanes. During Polymarket US REST's HTTP 429, its lane waited for the
provider retry time, and the stream remained independently available. From
10:05:00 to 10:11:32 PM, retained Polymarket US evidence included 160 REST
HTTP 200s, 45 REST HTTP 429s and 53 stream images. The sampled lane recorded
no transport rotation. On the
signed-in board at 10:06:12 PM, Kalshi Dallas–Philadelphia Over 234.5 was 28¢.
Its exact HTTP receipt arrived at 10:05:16.854 and the revision committed at
10:05:17.882. Follow then showed the unchanged 28¢ confirmed at 10:05:52, and
Games history displayed the original revision at +257 with 28% implied.
[Exact native SQL join](../../../.local/quote-recovery-20261216/browser-kalshi-sql.jsonl)

SportsGameOdds dispatched the ordinary 49ers–Chargers reference read at
10:06:34.856. The accepted original arrived at 10:06:35.139 and the working
quote committed at 10:06:37.332. The ledger resolved one returned object. The
working offer revision and signed-in inspector both show DraftKings at −650
away and +476 home. The acquisition was partial with an observed cursor and
all requested event IDs returned. The collector's evidence labels it
`working_surface_only`.
[Ledger](../../../.local/quote-recovery-20261216/hosted-sgo-ledger.json)
· [Markets evidence](../../../.local/quote-recovery-20261216/browser-witnesses.json)
· [Hosted observations](../../../.local/quote-recovery-20261216/hosted-observations.jsonl)

The installed collector waited on both ordinary native REST lanes during the
10:20 PM T−10 window. Southern University–Oregon committed on attempt one at
10:20:06.470 PM, 53.530 seconds before the deadline. Both REST attempts in the
pre-capture sample preceded the 10:19 PM protection window. When the window
ended, the next ordinary Polymarket US REST and Kalshi REST publications were
visible in PostgreSQL by 10:21:09.861 and 10:21:13.419, respectively, under the
same collector runtime.
[Protected capture](../../../.local/quote-recovery-20261216/installed-protected-capture.json)
· [Window observations](../../../.local/quote-recovery-20261216/hosted-protected-window.jsonl)
· [Post-window publications](../../../.local/quote-recovery-20261216/after-protection.json)

Dead pools, retained receipt recovery and replay after collector replacement
were proven in disposable environments. The hosted observation establishes
ordinary collection and one naturally paced Polymarket US REST response.
Per-market and long-running freshness remain open.

## December 16 — Kalshi and Polymarket US book transport recovery

At 9:05 PM Eastern, signed-in Markets ranked the Lakers −7.5 Kalshi
offer at 25¢ and +15.35% recorded EV with a book over two hours old. The
selected BetMGM reference was from 9:02 PM. Manual refresh advanced the
board timestamp and returned the same venue receipt. The Polymarket US
Under 213.5 for the game used a 1:35 PM REST observation, while the
stream continued to publish other instruments for the same game.

The hosted collector on `796141be` was still planning Kalshi reads.
Its last successful Kalshi response was 6:59:43 PM. The retained
Kalshi transport sample included 84 attempts without an HTTP status.
A fresh client inside the collector container reached the same venue
and returned a 32¢ ask for the exact spread. The running collector
held 100 peer-closed TLS sockets, 98 on the Kalshi endpoint. The REST
client is shared by both venues. Recent SportsGameOdds receipts
were still committing, including the reference for this spread.

The collector-only restart at 9:11 PM followed the active capture
preflight. Dispatch resumed with no Stop or source pause. At 9:12:22 PM
Kalshi received the exact 32¢ book, committed it at 9:12:25 PM, and
recalculated recorded EV to −9.46%. Polymarket US REST resumed for
multiple markets, including an exact same-game instrument with a
retained earlier transport failure. The signed-in board showed fresh
Kalshi quotes through the ordinary game search.

The native REST client now lets its bounded transport finish pool
cleanup after a caller's cutoff. Queued work checks for a live reader
before dispatch. Shutdown joins owned reads before closing the shared
pool. A one-connection HTTP/1.1 replay reproduces the next-request
failure on the installed baseline and verifies that the repaired
client closes the first connection and then returns HTTP 200.

At 9:16 PM, a direct read of Polymarket US Under 213.5 returned 28¢
while Markets still held 27¢. The normal collector committed 28¢ at
9:20:13 PM. The signed-in board showed it at 33 seconds old and the
same Kalshi spread at 32¢ and 47 seconds old. The protected
Lakers–Minnesota capture committed at 9:20:12 PM before its deadline.

In the scheduler replay, 32 quiet stream markets took all six planned
slots for five consecutive turns without dispatching a REST request.
The planner now assigns the existing six slots after accounting for
settled stream coverage. An absent image or changed subscription keeps
the exact market eligible for fallback. The combined local gate passed
443 portable and 106 PostgreSQL cases.

## December 15 follow-up — workspace color and owner credential staging

The owner chose Soft Outline in steel blue with a 20% hover tint. In the
local workspace, links, buttons and navigation use the matching accent on
solid neutral surfaces. Market rows use a thin outline and the tinted surface
on hover, focus and selection. The inner keyboard focus outline stays visible
when moving between the bet and Follow buttons. Green, red and amber keep
their financial and status meanings. Chromium checked five local routes and
populated Markets at 390 and 1360 pixels in both themes, with reduced motion
and forced-color coverage. The focused run passed 23 cases and six subtests.
Preview (`.local/predict-soft-outline/markets-light-1360.png`)
· Focused results (`.local/predict-soft-outline/workflows.xml`)

Hetzner already had the web-only Novig Paper credential and the collector's
Kalshi, Polymarket US and SportsGameOdds credentials. Using SSH, the host copied
its existing owner bcrypt file into the dedicated mount for the new web
configuration and verified the contents and file permissions privately. All
four installed services stayed healthy, and unsigned public health requests
still returned 401. The GitHub environment has the restricted deployment key.
Optional Novig signed market data and ProphetX affiliate credentials were absent.
The hosted release still needs the permissioned proxy and Caddy admin socket
preparation in the [Hetzner runbook](../../hetzner.md#prepare-the-owner-proxy).

## December 15 cleanup and closeout

The cleanup uses the sole `main` checkout and the audit baseline
`173c08907c86403338d77da1f1799b5890ac6b2b`. The working-tree candidate manifest
is `02dd9781947c92213ddf47c73eec3c9c33b9c11733c308bfbc5e32fd850af2ec`.
The local web role runs on port 8786 with migration `151_execution_framework.sql`.
Local Settings originally returned 503 because the database was on schema 148.
Applying the three existing migrations restored the Settings read. The local
data role started stopped and is still stopped. There is no local source
configuration at the launcher's default path. Disposable PostgreSQL and
fake transports supplied the application, collector, signed connection, and
offsite fault evidence. Hosted web, collector and archive continue on the
revisions in the [installed release](#december-15-follow-up--novig-paper-week-report-and-guarded-release).
Read-only hosted SQL confirmed the original December 15–22 paper-only interval,
three variants, zero retirements, one Novig Paper order and distinct fill,
one disarmed Live configuration, enabled dispatch and no source pauses.
The signed-in study read at 9:52 PM Eastern also showed the collector
acknowledgement and the next T−10 window at 10:50 PM Eastern.
Candidate manifest (`.local/predict-cleanup-20261215-closeout/candidate.json`)
· Installed health and control state (`.local/predict-cleanup-20261215-closeout/hosted-readonly-final.txt`)
· Signed-in campaign readback (`.local/predict-cleanup-20261215-closeout/hosted-study-readback.json`)

### Recovery and storage

- **Paper dispatch and grading.** A series of transient database failures
  could exhaust the worker's attempts while the collector stayed alive. The
  two lanes reconnect independently and report last check, last durable
  progress, retry time and terminal SQLSTATE. In one disposable run both lanes
  exceeded the former five-failure ceiling. Restoring access in the same
  process preserved the missed window, produced one disposition for the open
  window and graded the saved decision once from its matching outcome. Stop
  interrupted backoff and an imminent protected capture took priority.
  Backend SQL cases (`.local/predict-cleanup-20261215-closeout/backend-sql.xml`)
- **SportsGameOdds.** The receipt-only branch used to commit a paid page and
  then reject it when the separate audit insert failed. Empty and all-filtered
  pages now accept through normal ingress and bind cursor writes to the exact
  page lease. A post-commit audit gap leaves the settled receipt and scheduler
  disposition intact. Retained membership can repair a filtered event's local
  audit. Disposable SQL and fake paid transport exercised original charge and
  digest, cursor continuation under a replacement worker, retries, source
  pause and Stop, stale lease rejection, and post-commit interruption.
  Receipt replay (`.local/predict-cleanup-20261215-closeout/receipt-final.xml`)
- **Offsite.** A selected market or originals lane could defer for disk runway
  while the overall report said `completed`. The report now derives the run
  result from the selected lane results. It preserves successful sibling
  receipts, reports deferred and partial work, and keeps vacuum or backup
  replacement work visible as pending maintenance. Deferrals allow normal
  rescheduling. Forty-three offsite checks covered low runway, mixed results,
  protected-capture priority, the next eligible pass, and exact verification
  before reclaim. Offsite cases (`.local/predict-cleanup-20261215-closeout/offsite.xml`)

```python
delay = backoff[min(status["failures"], len(backoff)) - 1]
```

At the seventh transient failure this still schedules another check at 60
seconds. The Stop event interrupts the same wait. For receipt-only admission,
the SQL transaction calls `accept_working_receipt` and commits before
`record_working` runs. If that second write fails on an all-filtered page, the
worker still reports the accepted attempt, settled charge and next cursor.

### Owner access and retention

- **Novig Paper and export metadata.** Settings loads saved connection and
  fill evidence. The explicit recheck shares one signed request among
  concurrent callers and bounds elapsed time and response size. The retained
  fill remains visible on a failed probe. Both export HEAD calls returned 405
  before query or streaming work. The active hosted Paper order was read back
  using its existing durable records. The fake transport exercised the
  five-second deadline and 64 KiB response limit, with zero upstream calls on
  Settings reads and one shared call on concurrent rechecks.
- **Owner sessions.** The revised managed deployment uses a permissioned
  web socket and a server-side, per-session expiry and revocation store. A
  password-file change invalidates sessions minted under the old revision.
  The private host account and separate container health route remain
  compatible with the existing deployment. The hosted service still uses
  the previous deployment; the runbook covers the socket preparation and
  rollback before a guarded installation. Actual Debian Caddy 2.6.2 verified
  Basic sign-in, both individual revocation paths, expiry, password change,
  reload, rollback and health using disposable credentials.
  [Hetzner runbook](../../hetzner.md)
  · Linux proxy smoke (`.local/predict-cleanup-20261215-closeout/proxy-linux-bookworm-final.log`)
- **Raw failures and source scan.** List, exact detail and export use one
  24-hour receipt cutoff. Bounded maintenance retires expired raw failure
  frames without aging protected captures or immutable research records via
  that policy. The redacted source scan checks tracked compressed members
  within bounded expansion, preserves archive bytes and reports member
  paths. Both dependency lock surfaces reported zero known advisories. The
  current scan returned zero findings. Private review of 1,215 historical
  matches found no confirmed private credential exposure. The two tracked
  sealed ZIPs matched their baseline bytes.
  Redacted scan metrics (`.local/predict-cleanup-20261215-closeout/source-scan-integrated/secret-metrics.json`)

### CI and repository maintenance

- Source-only changes to the Novig signed stream and ordinary publication
  select the owning fee, ingress, Stop, expiry and rollback cases. Both
  evidence paths require activation, report/export and frozen price audit
  independently. The pinned Ruff format and maintained Markdown checks pass.
- The replay from [failed run 49689211288](https://github.com/dock108dev/predict/actions/runs/49689211288)
  to [guarded run 49692415818](https://github.com/dock108dev/predict/actions/runs/49692415818)
  now retains `c6daabea` as the installed comparison. Complete first-attempt
  job evidence proved preflight failure and a skipped release with zero steps.
  The resulting 66-path plan carries both the failed candidate's changes and
  its correction. Ambiguity still broadens validation. The measured sample of
  100 runs contained 11 same-revision push and dispatch pairs. Matching
  completed preflights overlapped, and their reports lack enough context to
  qualify cross-run reuse. Guarded/manual recovery stays available.
  CI comparison (`.local/predict-cleanup-20261215-closeout/release-selector-witness.json`)
  · Duplicate run sample (`.local/predict-cleanup-20261215-closeout/duplicate-runs.json`)
- Dashboard fixture-only and disposable-SQL browser journeys now live in
  separate modules. Collection still yielded the same 44 case identities
  and assertions. The size review kept shared transaction and reducer owners
  together where a split would divide the same authority or revision turn.
  The active package drops the E4 six-migration verifier; the E2 and E3
  verifiers are checkout-only and require their historical inputs and schema.
  Applied migrations, retained readers, sealed ZIPs and bound test oracles
  stay available. A fresh wheel installed successfully and its archive
  membership confirmed the verifier removals. The README setup walkthrough
  passed on a disabled sample, a preserved existing config, and invalid JSON.
  Wheel evidence (`.local/predict-cleanup-20261215-closeout/wheel-closeout/membership.json`)

### Integrated verification

The single consolidated portable run passed 4,623 Python cases and 59 client
suites in 17 minutes 23 seconds. All 12 portable skips required PostgreSQL and
passed in the disposable SQL lane. Portable report (`.local/predict-cleanup-20261215-closeout/portable/metrics.json`)
· Additional SQL skip replays (`.local/predict-cleanup-20261215-closeout/portable-sql-skips/junit.xml`)

The routed PostgreSQL 16 and Chromium run passed 156 cases and 17 subtests.
Its one skip requires a bounded captured recovery population. The plain
Chromium run passed 55 cases. Markets, Games, Experiments, Settings and
Administration opened on the restarted local app at 390 and 1360 pixels.
The same widths passed the worker retry-status and Paper recheck UI checks.
The extended CI tooling run passed 291 and 98 subtests. The one macOS skip
passed in Linux with a read-only fixture mount and networking disabled.
The pinned lint and format checks, Actions and shell syntax, 73 maintained
Markdown guides, selector contracts, asset drift and both dependency
locks passed. SQL and browser evidence (`.local/predict-cleanup-20261215-closeout/routed-sql-browser/junit.xml`)
· Routed Chromium (`.local/predict-cleanup-20261215-closeout/routed-browser.xml`)
· CI tooling (`.local/predict-cleanup-20261215-closeout/ci-tooling-final.xml`)

The rebuilt `web`, `collector` and `archive` images completed the disposable
Compose rehearsal, including web replacement, role restriction, same-volume
rollback, recoverable backup and reactivation. The Stop, SportsGameOdds pause
and settled and held ledger rows survived. Docker Desktop needed a Linux curl
client beside the Unix socket; the original macOS client could not reach
across the VM. Final Compose rehearsal (`.local/predict-cleanup-20261215-closeout/compose-smoke-final.log`)

### Operating evidence still due

The 95% within ten seconds target requires eligible natural Dashboard viewport
observations. In the controlled replay a reprice painted on Dashboard and
Follow in 1.710 and 1.732 seconds. The withdrawal painted in Follow in 0.863
seconds and its Dashboard row was outside the viewport. The browser reopened
the withdrawn revision and the original saved quote with their exact lineage.
Controlled delivery (`.local/predict-cleanup-20261215-closeout/delivery-frames.log`)

In a read-only signed-in observation on the existing hosted revisions at
9:50–9:51 PM Eastern, one ordinary paid receipt joined to four material
revisions after 4.826 seconds to SQL admission. The full ten-second observation
showed four absent consuming responses for those revisions. No offscreen or
coalesced revision was identified by the observer. Follow was tracking a
different offer. There were zero eligible timed viewport observations and the
95% rate remains open. Installed baseline observation (`.local/predict-cleanup-20261215-closeout/installed-baseline-natural.json`)

The workstation's local `NEXT_STEPS.md` groups delivery, T−10 coverage,
and earlier-start evidence into one eligible natural run.
[Live observation procedure](../../hetzner.md#observing-a-live-slate)

BetMGM New Jersey coverage
and production backup runway retain their original evidence dependencies.
Hosted proxy preparation and a guarded rollout require authorization for this
candidate. The active study continues on the installed revisions.

Review decision: Cross-run CI deduplication | Conditional improvement without a local review dependency | Kept independent preflights because the overlapping runs lacked a safely reusable qualified result.

## December 15 follow-up — Novig Paper, week report and guarded release

The owner authorized the Novig Paper connection, read-only week report,
Polymarket US cutover, and release verification while the original study runs.
Kickoff used the sole clean `main` checkout at `8edb6f22158bd4d735b0cc69098408da4d69738b`.
The source and price presentation changes from the brief are already in
`643e160c` and `8edb6f22`. The integrated release candidate is in progress.

| Writer | Owns |
| --- | --- |
| Novig execution | Private credential configuration, signed order reconciliation, and execution status |
| Experiment reporting | Read-only week report, export, original decisions and grade evidence |
| Source and delivery | Native source authority, dispatch scope, and receipt-to-frame evidence |
| Release lead and UI QA | Shared price presentation, cross-workstream integration, host preflight, guarded deployment and installed verification |

Use the first eligible ordinary collection event after installation to verify
actual SGO scope. A fresh native receipt must link to the displayed exact
instrument. Qualify a reprice and withdrawal through replay or naturally
available receipts, recording which revisions each viewport actually renders.
The existing 95% within ten seconds target is a production measurement. The
release records the observed denominator and coverage available through the
next ordinary eligible request, with any missing natural witness retained as
an operating evidence gap. The owner review covers the installed engineering
and the week-to-date report. The original 168-hour study and final analysis
continue on their existing schedule.

At kickoff, all four hosted services were healthy. Web, collector and archive
ran `c6daabea` with schema `151_execution_framework.sql`. Collection was running with dispatch enabled
and no source pauses. The original campaign identity, interval, three variants,
collector acknowledgement, disarmed cash configuration, and the retained
Iona–Charlotte audit and screenshot were read through the owner session.
The host had 13.3 GB available and the storage view reported 1.53 GB of
PostgreSQL runway and 12.26 GB of filesystem runway after reserved captures
and an ordinary page. The latest off-host backup was verified at 7:12:44 PM
Eastern and the market archive cycle finished at 7:39 PM Eastern. The release
has no schema migration. The preflight checked the existing recovery point
and did not run a new migration backup or restore. Both running role images
excluded `orjson`.

The guarded candidate attempts at `643e160c` and `8edb6f22` stopped before
deployment. The retained failures include legacy alias fixtures and a browser
expectation for the old 31% Novig presentation. The integrated candidate
verifies the actual native authority and checks the 3.23x display against the
same exact quote revision.

### Installed verification

[Guarded release 49692415818](https://github.com/dock108dev/predict/actions/runs/49692415818)
installed `7573579b0b77c20b8bec8e527071411e6cb2095d` on web, collector
and archive with schema `151_execution_framework.sql`. CI passed 1,280
portable, 269 PostgreSQL and 97 Chromium cases, plus their subtests, lint,
release source scan and proxy smoke. Release preparation took 42.7 seconds.
All four hosted services were healthy at readback. Web and collector excluded
`orjson`. Disk availability was 13.38 GB. After capture reservations and an
ordinary page, PostgreSQL and filesystem runway were 1.54 GB and 12.30 GB.
The ledger kept its active window, limits and 181 interrupted reservations.
Dispatch remained enabled with no source pauses.

Signed-in [Settings](https://predict.dock108.dev/settings#execution) showed
the verified Paper connection at 390 and 1360 pixels. After web replacement,
two signed reconciliation reads returned the same original order and wallet
debits of $0.00485 purchase cost and $0.00008 fee. Hosted SQL confirmed one
original dispatch and one distinct fill. Novig Live stayed disarmed. The
credential is available only to web. The production-public Novig study kept
its original interval, production book policy and all three variants. Four
saved taker tickets and the Iona–Charlotte audit reopened byte for byte.
Paper lifecycle evidence (`.local/novig-paper-integration-20261215/installed-lifecycle.json`)
· Installed campaign and audit (`.local/novig-paper-integration-20261215/after.json`)

The first accepted ordinary SGO receipt after install arrived at 8:30:46.690
PM Eastern. Its actual three-game refresh included Kalshi, Novig, ProphetX and
ten reference sportsbooks. The recorded 13-book scope excluded `polymarket`.
The retained replay verifies narrowed dispatch against frozen checkpoint
declarations and historical alias readback. Direct native Polymarket US owns
current prices even when the old fallback flag is off.

The direct native Denver–Portland Over 245.5 book arrived at 8:32:19.347 PM
Eastern and published at 8:32:21.141. The signed-in 390-pixel Dashboard showed
29¢ (+245). Data export reopened the same market, outcome, offer revision,
receipt digest, and exact 29/100 ask. The optional Administration receipt
row was unavailable at its audit storage cap. The retained native owner
export supplied the source-to-price join.
Installed Polymarket evidence (`.local/novig-release-delivery-20261215/polymarket-candidate-upcoming.json`)

The controlled SGO replay reused the original receipt after an injected SQL
timeout, with one provider attempt. The reprice reached Dashboard and Follow
in 1.506 seconds. The withdrawal reached them in 0.761 and 0.776 seconds,
respectively. Both cases reached the viewport within ten seconds. A separate
ordinary receipt at 8:32:38.924 PM committed 66 material server revisions in
7.686 seconds. The signed-in Dashboard tab received the commit notice but
its 50-row scope supplied no matching response before that receipt's ten-second
deadline. Follow tracked a different offer. There were zero qualified viewport
observations for timing from that receipt. The 95% operating target remains
open under natural viewport coverage. A second signed-in observation focused
on Gardner–Wake Forest through the 8:36:33.801 PM ordinary refresh. That
receipt committed in 5.110 seconds with zero retries and produced zero
material Dashboard revisions for either surface to time.
Controlled replay (`.local/novig-release-delivery-20261215/controlled-delivery.json`)
· Ordinary source and browser evidence (`.local/novig-release-delivery-20261215/candidate-installed.json`)
· Focused Follow observation (`.local/novig-release-delivery-20261215/candidate-installed-follow-up.json`)

The installed [Novig week report](https://predict.dock108.dev/experiments?view=novig-week)
exports frozen decisions, original terms and matching grades. At 8:31 PM
Eastern it showed two Win $25 and two Win $5 tickets, all four pending,
and eight post-only intents with unknown fills. The original DraftKings
Iona–Charlotte 136.5 pair produced 0.7894% EV versus 3.0107% saved EV on the
same Novig inputs. Two taker variants reopen a single direct capture. Two
selected occurrences lacked BetMGM New Jersey coverage. The late ETSU
diagnostic stays in its original evidence and the decision audit keeps its
recorded coverage gap. A disposable expiry case verified that pending grades
remain visible as the decision window closes.

The installed report review found that Pacific–New Mexico State produced
110 schedule identities per variant for the board's old 8:30 PM kickoff
while Data tracked a 9:00 PM reschedule. The game counted
once in coverage, but assessment totals could repeat its reasons. The report
follow-up binds the counts to the game and target time and retains the exact
schedule identity for the selected assessment and first qualifying witness.
The prior collector's last retained evaluation of the old occurrence was at
8:29:24 PM. Those retained assessments showed zero qualified offers. The
collector replacement overlapped the remainder of that old board window,
leaving its final 36 seconds without a retained assessment. The original
evidence retains both reported kickoff times.
At 8:35 PM the same campaign acknowledged the next due game. The separate
protected Sam Houston State–Nebraska Omaha checkpoint captured on its first
attempt within the saved one-minute deadline.

The recovery candidate used one hosted read-only snapshot to compare the old
and corrected report. It reduced 441 exported trail rows to 114 decision-window
rows and Pacific's 330 rows to three. The repeated `no_accepted_offer` reason
fell from 113 to four per variant, with all 12 selected records and direct
reference comparisons preserved. The exact reschedule evidence remains
addressable. The ordinary off-host archive cycle finished at 8:37:39 PM,
verified the market export and completed receipt-original processing.
Report comparison (`.local/novig-week-report-release-20261215/hosted-rebound-final-before-after.json`)
· Archive status (`.local/novig-paper-integration-20261215/archive-after.json`)

Markets, Games, Price audit and Settings were checked at 390 and 1360 pixels.
Novig prices lead with the multiplier in the list and calculation detail.
The original Iona ask reopened as 2.08x (48¢), with the 136.5 total, reference
odds, fee and modeled value still separately readable.

[Guarded recovery 49695379831](https://github.com/dock108dev/predict/actions/runs/49695379831)
installed the report correction on `79ae436c56163d87e9cacaf035d0458790b31a48`.
The required 287 portable, 43 PostgreSQL and three Chromium cases passed,
along with their subtests, release source scan and proxy smoke. Web and
collector started at 8:48:08 PM Eastern, between decision windows. The
installed report used three Pacific rows representing all 330 retained
schedule witnesses. The earlier occurrence was excluded as rescheduled and
the 9:00 PM schedule was present. Signed-in verification independently
replayed the original Iona economics and both variants opened the same
image. Paper remained verified through the second web replacement with
one dispatch and one signed fill. SQL schema, active collection controls,
provider window, limits and all 181 interrupted reservations matched the
earlier verified state. Both runtime images continued to exclude `orjson`.
Report export (`.local/novig-week-report-release-20261215/installed-79ae436-export.json`)
· Paper lifecycle (`.local/novig-paper-integration-20261215/79ae436c/installed-lifecycle.json`)

The 8:50 PM Eastern collector check acknowledged eight due games. All eight
protected checkpoints captured on the first attempt by 8:50:31.788 PM,
ahead of their 8:51 PM deadlines. A subsequent ordinary refresh received
at 8:51:13.657 PM yielded once on a busy current-row writer. The same
receipt committed 16 material revisions after 10.546 seconds. The Dashboard
observer saw no matching response by the deadline and Follow tracked an
unaffected offer. The backend timing exposes a real delay before viewport
adoption. This sample supplies zero eligible viewport observations for the
operating rate. The exact 20:30 SGO original also reopened after recovery.

On the same collector revision, the Denver–Portland spread direct book
arrived at 8:50:52.788 PM, committed at 8:50:54.395 PM, displayed 41¢ (+144),
and reopened in Data as 41/100 with the matching receipt identity and digest.
Earlier superseded working snapshots had rotated by this read. Their exact
release exports are retained. The independent Administration audit was at its
64 MiB cap, so the fresh link uses the price owner's durable receipt evidence.
Final collector source and timing evidence (`.local/novig-release-delivery-20261215/recovery-installed.json`)
· SGO original reopening (`.local/novig-release-delivery-20261215/source-final-originals.json`)

[Guarded web release 49696533423](https://github.com/dock108dev/predict/actions/runs/49696533423)
installed `9dff7acd41f3a78e042a42df21dff1b333f88f0a` on web at 8:55:34 PM
Eastern. Collector and archive reused `79ae436c56163d87e9cacaf035d0458790b31a48`
and kept their 8:48 start times. All services passed health verification,
with schema `151_execution_framework.sql` and `orjson` absent from web and
collector. CI passed 180 portable, 34 PostgreSQL and eight Chromium cases,
plus their subtests, the release source scan and proxy smoke.

The last web change corrected inherited minimum table width that clipped the
reference pair and clock on a phone. Signed-in checks at 390 and 1360 pixels
showed all report cells in bounds. The first mobile Settings navigation after
replacement timed out at 12 seconds. The retry opened the signed verified
connection and disarmed cash configuration. SQL still showed the single
Paper fill. The first two guarded receipts and their original evidence are
retained alongside the final installation.

At 8:56:14 PM Eastern, the report showed 45 distinct due games per variant,
38 closed windows and 37 games with terminal decisions in all three variants.
Win $25 and Win $5 each had four tickets and four pending grades. Modeled
commitments were $89.25 and $17.86. All eight post-only intents still had
unknown fills. Three retained reference captures supported four priced
comparisons, including the two Iona variants. The Cal Poly–Colorado 158.5
pair was a line mismatch for the saved Under 157.5 decision. Two selected
occurrences lacked BetMGM New Jersey coverage. Full-week results follow the
original December 22 expiry. Natural viewport coverage for the 95% operating
target remains open.
Final report export (`.local/novig-week-report-release-20261215/installed-9dff7acd-export.json`)
· Narrow report evidence (`.local/novig-week-report-release-20261215/installed-9dff7acd-iona-390.png`)
· Final image inventory (`.local/novig-paper-integration-20261215/host-inventory-layout.txt`)

## Active experiment — Novig · Final 10 Minutes

**December 15 activation record.** The hosted Novig paper campaign continues
while the authorized follow-up above is in progress. Existing scheduled
operations continue.

At 7:20:10 PM Eastern, the durable readback showed the original campaign
active in paper-only mode. The signed-in Experiments page showed the active
campaign and collector check. The collector checked at 7:20:00 PM Eastern,
recognized four due games, and reported 7:50 PM Eastern as the next window.
The prior slate had already saved four paper tickets across two games and
five post-only intents. The Iona–Charlotte audit retained its usable
DraftKings pair and screenshot. [Hosted experiment](https://predict.dock108.dev/experiments?view=novig-week)

The December 15 assignment deploys and starts the 168-hour Novig paper week.
The initial release includes three isolated variants, retained price audit
and a disarmed Convert to live preview. The release finishes with installed
activation readback and collector schedule acknowledgement.

Started from local `9a3bedd9` with the Polymarket US source follow-up in
progress. Before rollout, the hosted web, collector and archive were on
`382e71b8` with schema 148 and healthy services. Win $25 · After fees · Dec 8
was active, collection dispatch was enabled and no sources were paused.

Guarded release [49672452733](https://github.com/dock108dev/predict/actions/runs/49672452733)
installed web, collector and archive at `1def5614d8f09525c19a871e226975391103caaa`
with schema `151_execution_framework.sql`. The exact candidate passed 827
portable, 141 PostgreSQL and 94 Chromium cases, plus the release scan and
proxy smoke. Post-release readback preserved the existing active Win $25
campaign, all 654 decisions, 56 grades, seven retirements and collection controls.

[Novig · Final 10 Minutes](https://predict.dock108.dev/experiments?view=novig-week)
is active. Experiment ID
`2a43aff6ce9bd211f49e94174809a0860a7dacd081c9dbb3f506b8df4617c218`.
The window opened December 15 at 6:27:10.592577 PM EST and closes December 22
at 6:27:10.592577 PM EST. The initial attempt hit the current-row writer's
lock timeout. The retry activated once, and a second successful request
returned the same identity and interval. The collector acknowledged it
at 6:27:10.678267 PM EST and reported zero games due. The next scheduled
window at that check was December 15 at 6:50 PM EST.

The signed-in [Convert to live preview](https://predict.dock108.dev/experiments?campaign=2a43aff6ce9bd211f49e94174809a0860a7dacd081c9dbb3f506b8df4617c218&view=convert-to-live)
saved disarmed version 1 with all dollar limits unset and approval on each
order. The deployed mock reconciled 100 native units and $0.00747 in fees
after its simulated timeout, replay and Stop. No Paper trading key pair is
configured. The installed Price audit route passed smoke, and the 47¢ to
48¢ pass, exact line mismatch and frozen readback passed in disposable
PostgreSQL and browser checks. Hosted direct sportsbook evidence still
requires a reviewed profile and authorized Firecrawl or Playwright access.
Post-only fills remain unknown where the retained book and trade evidence
does not establish queue position.

The release milestone closes at verified activation. The seven-day
observation and results review follow separately.

### Hosted direct sportsbook capture

The direct-capture follow-up is installed on web and collector revision
`546ccdeb0e3d77194bf7d08311c81bc850766be0`
([release 49676721055](https://github.com/dock108dev/predict/actions/runs/49676721055)).
The collector opts into Firecrawl's public keyless endpoint. The
Win $25 sample makes one uncached request for the named reference's exact
event and stores the two main prices, clocks, URL and screenshot. Bookmaker
access, the 30-second pairing tolerance and collection Stop still apply.

At 6:42 PM Eastern, the installed collector captured the Austin Peay–Seattle
full-game spread from FanDuel (+14.5 at −102 and −14.5 at −120)
and DraftKings (+14.5 at −105 and −14.5 at −115). Both returned their
10:00 PM Eastern kickoff and a screenshot. At 6:47 PM it read Caesars'
North Texas–Buffalo pair and screenshot through the same canonical event
ID. Caesars showed 9:10 PM Eastern against Predict's 9:00 PM reference
schedule. The audit preserves that difference and leaves paired EV empty.
The exact New Jersey BetMGM event returned HTTP 403 directly and a closed
page via Firecrawl. Its separate public regional page cannot establish
the New Jersey reference prices.

Disposable PostgreSQL verified the keyless worker path, one request claim,
saved screenshot and reopening after working quote removal. These three
hosted source probes used live prices and did not create a campaign ticket.
The active paper week kept its original identity and activation interval,
and collection remained enabled with no pauses.

The first live check at the 6:50 PM Eastern window produced two baseline
decisions. The [Iona–Charlotte ticket](https://predict.dock108.dev/experiments?campaign=2a43aff6ce9bd211f49e94174809a0860a7dacd081c9dbb3f506b8df4617c218&view=ledger&trade=847f99bd0e5be5b364de2d1ad4c0d7b671c865b204c922df75dee116c16286bf)
retains DraftKings' over 136.5 at −114 and under 136.5 at −106, captured
17.96 seconds after Predict observed the decision quote. DraftKings listed
7:05 PM against the reference's 7:00 PM. The signed-in browser reopened the
audit after refresh and read the 270,977-byte screenshot with the stored
digest. The Northern Kentucky–East Tennessee State ticket originally saved
an identity gap because DraftKings displayed “ETSU.” The audited original
gap remains in its record.

Current web and collector revision `f6a2bc89d4a18919180dfe38a1b47061fa52d081`
([release 49677930797](https://github.com/dock108dev/predict/actions/runs/49677930797))
uses the reviewed NCAA member aliases to resolve that exact team-name case.
An installed follow-up read matched ETSU to the original event and captured
the two 148.5 prices and a screenshot. Its 274.80-second skew was outside the
30-second pairing tolerance, so the read was kept as a diagnostic and the
original decision audit was preserved. At closeout the campaign still had its
initial interval, two baseline decisions, two direct outcomes, and one
retained screenshot.

The audit comparison follow-up deployed web and collector revision
`c6daabea6d1acc82ac47e92f8303a016d105b941`
([release 49679268146](https://github.com/dock108dev/predict/actions/runs/49679268146)).
It applies the existing 15-minute kickoff tolerance after exact event and
market identity, keeps the 30-second quote pairing limit, and requires both
observations before the earliest recorded kickoff. The Iona–Charlotte audit
now pairs its original saved DraftKings capture and displays the five-minute
kickoff difference. Direct-reference EV on the original Novig trade terms is
0.79% against 3.01% at the saved reference. The signed-in readback reopened
both values and the original screenshot after refresh. The earlier coverage
gap remains in the underlying saved record.

### December 15 hosted experiment cleanup

Owner-authorized cleanup removed the other 15 hosted campaign records,
including their 677 decisions, 57 grades and 498 timing trails. It also
removed 479 saved replay runs and their 5,560 result versions, definitions,
findings and grading jobs. The three Novig variants, their decisions and
audits, shared odds and scores, and collection controls were preserved. A
fresh private off-host PostgreSQL backup was restored and used to rehearse
the deletion before the live transaction. The live transaction kept foreign
keys enabled and restored all eight named immutability triggers before commit.

The signed-in Experiments page lists only the Novig paper week. An old
campaign and replay both returned HTTP 404. The collector checked the
campaign again at 7:34:35 PM Eastern, the two taker ledgers reopened, and
the saved Iona–Charlotte screenshot matched its pre-cleanup digest.
[Hosted experiment](https://predict.dock108.dev/experiments?view=novig-week)
· Cleanup transaction (`.local/experiment-cleanup-20261215/hosted-delete.log`)
· Signed-in readback (`.local/experiment-cleanup-20261215/hosted-readback.json`)

## Polymarket US source scope

The December 15 owner direction is to use the Polymarket US API for current
Polymarket prices. The previous hosted board published direct Polymarket US
books alongside an aggregate path that asked SGO for `polymarket` and could
use that alias for working prices when the legacy direct adapter flag was off.

The installed cutover binds current Polymarket US pricing to the native feed,
excludes the SGO alias from new Monitor and checkpoint requests, and keeps
older alias observations available in explicit historical reads. Pending tasks
preserve their frozen declarations and record the narrower actual request.
The normal Dashboard and paper decision paths continue to read committed native
books. The installed verification above records the native book and the first
ordinary request's dispatched bookmaker scope.

## December 14 follow-up — Fee coverage, dashboard recovery and archive gaps

The December 14 hosted watch ran from 7:08 to 8:38 PM Eastern. SGO reference
quotes kept advancing and all 90 board samples returned priced markets from
Kalshi, Polymarket US and Novig. The watch samples are in
`.local/sgo-monitor-20261214-1908/samples.jsonl`. The follow-up starts from local
`main` at `52a22b38`, hosted web at `99ee4eab`, hosted collector and archive at
`d16d8385`, and schema `148_market_evidence_archive.sql`. Recheck these before
making an operational change.

Follow-up started at 9:52 PM Eastern on the sole `main` checkout. Running
image labels match the recorded web, collector and archive revisions. All
three services were healthy and the host volume had 13 GiB free. The 9:37 PM
scheduled retry reverified the 89-body batch and completed heap and TOAST
vacuum. It removed 16,643 dead TOAST tuples and reported zero remaining dead
tuples, with no second deletion or accounting debit. The 8:37 PM pass had
reported those tuples as dead but still visible. Exact blocker attribution
and reuse during subsequent intake are separate checks.

Installed verification ends once the candidate has exercised one ordinary
scheduled sweep, a naturally due T−10 window and one eligible archive cycle
with exact historical readback. Use disposable PostgreSQL and browser cases
for deliberate fault injection.

### Follow-up evidence and implementation

- Replayed the ten original captures read-only. They contain 3,072 offer
  records, including the 2,740 fee refusals in the watch. The original
  capture digests and replay results are retained under
  `.local/sgo-followup-20261214/`. The 2,947 log warnings count messages,
  including repeated evaluations. The checkpoint detail now projects the
  reason counts from each saved fee input.
- Novig publishes a 0.03 coefficient for retail pregame straight takers and
  nearest-$0.00001 rounding with half-up ties. Kalshi's official series API
  confirmed the three MLB series moved from a 0.5 multiplier to 1 and the
  other 15 reviewed series retained their terms. The complete series and
  event history and official rounding section were rechecked. Apply the
  new schedules prospectively after the normal product verification. Model
  Kalshi public estimates with the configured conservative cent grid unless
  the direct-account precision is independently bound. The December 9
  ProphetX retail straight schedule changes the public estimate to an entry
  fee on each fill, with coefficient 0.025 for takers and cent rounding with
  order carry. Verify its official PDF prospectively. Keep the ProphetX API
  account terms and SGO Polymarket alias excluded. The captured alias lacks
  a Polymarket US market ID nor an exact outcome and settlement witness.
  [Novig fee schedule](https://support.novig.com/en/articles/16195057-fees-on-novig)
  · [Kalshi fees](https://kalshi.com/fee-schedule)
  · [Kalshi rounding](https://docs.kalshi.com/getting_started/fee_rounding)
  · [ProphetX retail fee schedule](https://www.prophetx.co/lobby/t-c/trading-fees)
  · [ProphetX API account fees](https://docs.prophetx.co/docs/fees)
- The 7:26:22 PM read timeout was Washington Wizards at Boston Celtics,
  7:20 PM target, schedule beginning `d322418f033a`. The 8:14:52 PM timeout
  was Pittsburgh Steelers at Jacksonville Jaguars, 8:05 PM target,
  schedule beginning `6ba079ccd249`. Both trails retain the exact failed
  read clocks and a pass after the decision window closed without a trade.
  The next saved assessments finished at 7:28:58.828 PM for Washington–Boston
  and 8:14:59.377 PM for Pittsburgh–Jacksonville. Both recovered their read
  before kickoff and had zero qualified trades in the next saved assessment.
  The canceled statements have no returned quote revision. Their
  counterfactual candidate sets remain unknown. Both timed out screening
  the scoped working offer heads. A disposable PostgreSQL rehearsal held the
  actual current-row writer lock while paper read its candidate. It then
  retried that exact candidate and committed before the existing deadline.
  A separate statement-timeout rehearsal confirmed that the healthy game
  could commit while the affected game logged its failed read.
- Hosted locks sampled during the follow-up tied pregame recovery and
  other current-row advisory waiters to research retention accounting and
  native publication. The historical PostgreSQL log also shows the same
  current-row advisory lock on checkpoint discovery and men's D1 failures.
  Odds archive acknowledgement waited separately on its staging usage row.
  Market History hit a statement timeout while reading recent pulls.
  The monitor now keeps its accepted cursor on confirmed pre-dispatch
  storage deferral. Retention accounting projects the pull headers once and
  odds staging samples capacity before taking the acknowledgement row lock.
- The Coverage plan completed in 9.0 seconds for 5,312 offers during the
  baseline sample. It fetched the same Novig snapshot confirmation four
  times for each of 2,884 offers. The changed reader reuses that already
  joined snapshot and extracts the book clocks once. Markets wakes with a
  fresh board read. Market Coverage retries transient failures in the same
  filter scope and identifies the last successful read on its saved view.
- For the archive watch, 105 accepted ordinary attempts had 101 reconstructable
  page receipts, two empty responses and two cases with incomplete working
  or pregame membership. Each reconstructed identity used the verified
  original response, its exact accepted membership and a committed admission
  clock. The archive already held 84. The existing writer restored and
  read back the 17 missing identities in a new immutable shard.
  Its payload SHA-256 is `828ef460a9d59e746a8eaf1a2e798d1fc129afe5f9a2866b95d6bf01fd69b281`.
  This is a page-receipt result. The aggregate skip counter lacks the
  individual refused quote-change identities and predecessor inputs.
- CI run `49453020282` rejected the first candidate before the host handoff.
  The intentionally saved Markets view must preserve its fixed capture
  clock after a read error. Relative age now applies to delayed current
  views, while saved history retains its original date and time.

### Installed follow-up

- Run `49453959820` passed candidate checks and the guarded host rollout.
  Web, collector and archive all report
  `382e71b8ab8771fa8f924ad631e2cec09a272b7c` and healthy services. Schema
  remains `148_market_evidence_archive.sql`. Collection was enabled with
  no source pauses before and after the rollout.
- The production fee worker verified ProphetX at 10:26:21 PM Eastern,
  Novig at 10:26:25 PM and Kalshi at 10:26:51 PM. Independently checked
  three published moneylines for Middle Tennessee State at Auburn from the
  10:24:53 PM committed SGO response. The current calculations matched
  the reviewed formula, original posted price and per-order rounding.
  Each passed the current main-line ranking conditions. They are modeled
  posted-price estimates. The installed checkpoint still shows the frozen
  Polymarket `+286` with its specific US identity limitation.
- The configured Polymarket US retail benchmark still carried the old
  0.095 coefficient after the public review verified 0.11. The fee catalog
  now ends the old interval and applies 0.11 prospectively from 10:31:53 PM
  Eastern. The native Siena at Monmouth total had an exact matched outcome
  at `+100` with the current 0.11 schedule and a negative modeled return.
  The checkpoint price route is still SGO. The display alias supplies no
  authority to adopt that native market's fee or settlement.
  [Polymarket US fee schedule](https://docs.polymarket.us/fees)
- Authenticated Chromium at 390 and 1,360 px rendered a newer Markets
  publication on return to visibility without a reload. The board API
  reported zero provider requests. Market Coverage recovered automatically
  from an injected 503 at both widths. Exact stale revision rejection,
  expired snapshots and protection deferral passed in the browser fixture.
  Installed replay matched all ten capture hashes and their recorded
  results. The authenticated saved market, acquisition receipt, receipt
  audit, frozen decision, graded trade and experiment export matched
  their pre-release digests.
- The quote-history reconciliation decoded 55,809 original quotes across
  103 accepted ordinary attempts within the detailed watch boundaries.
  Of those, 16,587 matched both the retained working revision and the
  exact archival projection. Among that verified population, 11,450
  already had the exact top record, 4,087 repeated the preceding retained
  material, and 253 lacked a retained predecessor. Restored 797 exact
  changed top records and 305 associated definitions through the existing
  writer. The verified payload SHA-256 is
  `1b424011d2d45f0776abc706e9fb3c9c15a698ee2e4cb006b3a5e8e1f1c391f6`.
  Together with the page receipts, two verified shards add 1,119 records.
  The restored shards use the normal closed-UTC-day R2 upload policy.
  Another 38,982 parsed quotes lacked their exact working revision and
  240 fell outside pregame. Those populations cannot be subtracted from
  the 26,981 historical material staging skips.
- At 10:18 PM the odds staging queue was empty, with 16,509,296 verified
  records and 1,198,023 cumulative refused offers to staging. The
  watch baseline to cutoff produced 112,004 verified arrivals and
  26,981 additional skips. These counters start and end at different
  processing stages. At 10:24 PM the shared SQL guard was short
  31,545,495 bytes before another history write, after accounting for
  752,680,064 bytes of capture runway. The volume itself had
  12,936,855,552 bytes free. Protected intake retained its own runway.
  By 10:34 PM the installed archive had recorded another 3,135 shared-runway
  skips against the 10:18 PM sample while the staging queue drained to zero.
- The first installed market archive cycle verified and reclaimed 50
  bodies and released 33,497,752 accounted bytes. Its vacuum saw 50
  heap rows and 16,799 TOAST tuples still visible to a reader. The 10:37 PM
  scheduled retry reverified that batch, removed the 16,799 dead TOAST
  tuples and marked the batch vacuumed with zero remaining dead tuples.
  In the same pass it exported and reclaimed 69 more bodies, releasing
  33,436,332 accounted bytes. Its immediate vacuum kept the new batch
  pending. The oldest open PostgreSQL snapshot at that vacuum belonged to
  the collector transaction reading `comparison_snapshot.inputs` and
  populating the result desk index. The scheduled job verifies prior
  batches before retrying vacuum and can keep exporting during physical
  deferral. The 11:37 PM pass completed vacuum for all 69 with zero dead
  tuples and reclaimed 67 newly verified bodies in the same cycle. The
  unexported queue fell to 1,138. Staging odds history stayed blocked by
  the shared guard, with a 39,106,711-byte shortfall when sampled as that
  cycle started.
- From release through 10:40 PM, unexported market bodies fell from 1,324
  to 1,205. The oldest advanced from November 25 at 4:50 PM Eastern to
  November 26 at 4:50 PM Eastern, about 18 days and 6 hours old. Approximate
  reusable TOAST space rose from roughly 87.0 MB to 121.3 MB, with another
  34.0 MB still dead behind the latest in-flight batch. The relation's
  747.4 MB on-disk allocation includes those pages. Guarded live maintenance
  returned 52,445,184 physical bytes from `odds_archive_head` and
  25,550,848 from `current_sgo_history`. Each rewrite used the migrator's
  existing pressure, capture lock, disk and backup guards. At 10:41 PM
  Eastern, 14,547,095 additional shared bytes were still needed to reach
  the existing history admission floor. Shared SQL was 4,362,140,695 of
  5,100,273,664 bytes before the 752,680,064-byte capture and ordinary page
  reserve. The combined database limit still had 178,792,297 bytes of
  margin with the reserve applied. Host disk had 12,804,308,992 bytes free.
- The next naturally due T−10 window was Regis Pride at Stonehill Skyhawks
  at 10:50 AM Eastern on December 15. It committed at 10:50:03.219 AM,
  within its existing 10:51 AM deadline. The audit matched the original
  response hash, exact event membership, checkpoint and online evidence,
  and one settled provider credit from one dispatch. The concurrent
  ordinary sweep completed 55 events at 10:59:02 AM. The paper window
  closed with a pass at 11:00:01.685 AM. The new capture had two offers
  and zero numeric screening results. The reviewed fee mathematics was
  verified independently on eligible posted quotes.
- The 10:50 PM full discovery slot respected the existing 9,000-second
  pacing rule following the pre-release 9:50 PM sweep. The sportsbook
  committed another ordinary quote at 10:50:21 PM Eastern and the account
  had zero open holds at 10:51 PM. The next qualifying sweep started at
  12:20:00.761 AM Eastern on December 15 and completed at 12:27:39.166 AM
  after accepting 54 events across the six configured leagues. The
  ledger recorded 32 distinct discovery requests and 58 charged objects.
  All 32 returned HTTP 200 and settled once, with no open hold. Three
  ordinary refresh requests in the same period settled seven objects
  separately. Staging refused another 12,399 SGO archive changes between
  the snapshots before and after the sweep under the shared guard while
  accepted quote commits continued. The following 12:37 AM scheduled
  archive cycle finished vacuum for the prior 67 and reclaimed 47 newly
  verified bodies, releasing 32,624,679 accounted bytes. The backlog
  reached 1,091, a net reduction of 233 since release after the ordinary
  sweep. Odds staging remained empty with its separately measured refusal
  counter advancing.
- At 10:51 AM the market-body backlog was 469, down 855 from release and
  827 from watch cutoff. The oldest was December 3 at 9:50 PM Eastern,
  about 11 days and 13 hours old. A scheduled 10:37 AM archive cycle marked
  the prior 128 bodies vacuumed and reclaimed 78 newly verified bodies.
  PostgreSQL estimated 551,595,212 reusable TOAST bytes in that owner.
  Its unchanged physical allocation still counted toward the shared SQL
  guard. The live database had 159,365,271 bytes less than the
  736,951,424-byte capture and ordinary-page forecast required for staging,
  with 12,426,784,768 bytes of host disk free. That snapshot had 16,509,296
  staged and verified SGO archive records and 1,464,530 cumulative refusals.
- After the morning paper window closed, the installed migrator used the
  existing idle rewrite and backup guards to return verified market-body
  pages to the shared allocation. The first attempt stopped at a reporting
  type error before calling the rewrite and both services resumed. The
  corrected attempt compacted `market_pull_evidence` from 747,397,120 to
  187,432,960 bytes. The before and after inventories matched all 469
  online bodies, exactly 180,201,457 accounted bytes, and the SHA-256 over
  the ordered original body identities and digests. The guarded peak was
  5,332,884,503 shared bytes, within the idle transient allowance. The
  host had 12,447,944,704 free bytes with a 10,847,328,279-byte backup floor
  before the copy. Collector and archive restarted on the same release.
  The signed-in saved market, receipt, audit, frozen decision, grade and
  experiment export matched their pre-release hashes again. All ten
  original checkpoint replays also matched. The first ordinary traffic
  after restart staged 2,378 archive records without an additional skip.
- The 11:08:44 AM exporter verified 7,935 of the 8,040 changes staged
  and offered to admission after the rewrite. All 7,284 records in the
  first sampled cohort were independently read back in that shard. Its
  decoded SHA-256 is `99bfaf97a88b9d4f3fd12458cfb40f7321ab5eadf8a6f5432f59899ae36cbe83`.
  Another 105 newly staged records, 87,776 bytes, remained in the normal
  queue at 11:09 AM. The skip counter stayed at 1,479,087, with its last
  gap before the rewrite. At 11:09 AM the shared SQL margin was
  316,663,657 bytes after reserving 793,574,528 bytes for captures and an
  ordinary page, and host disk had 12,968,648,704 bytes free. Two further
  market bodies had arrived, leaving 471 unexported, down 853 since release.
  The market uploader retains 78 pending verification-linked vacuum markers
  for its next normal retry. R2 receipt policy for open UTC days still applies.
- Closeout on December 15 includes installed capture, ordinary sweep, normal
  archive retry and renewed staging evidence together with guarded hosted CI,
  portable tests, disposable PostgreSQL rehearsals and authenticated browser
  checks. The ten watch captures and two historical paper passes remain as
  recorded. The 1,119 reconstructed history records are independently
  verified. The recorded losses still lack an exact per-identity denominator.
  A further 283,294 refused changes accrued after watch cutoff and before
  staging reopened. They are outside the ten-capture watch reconstruction.
  Account-specific ProphetX API after-fee values still require the applied
  fee model, rate and assessment timing. The unverified SGO Polymarket alias
  still requires an exact US instrument, outcome and settlement binding.
  The installed recovery used existing capacity, provider budgets and
  retention terms.

### Original watch acceptance checks

- The ten saved T−10 captures contain 2,740 offer records with unavailable
  fees. Of those, 1,842 reported no current schedule for Kalshi, Novig or
  ProphetX. The hosted rules carry review flags for changed terms. Another 898
  came from SGO's `polymarket` feed without a verified Polymarket US fee
  identity. Review public evidence, resolve exact bindings where available,
  and show specific reasons for the remaining after-fee gaps.
- The 7:20 PM sweep stopped after four events with `ordinary_storage_busy`.
  The 7:50 PM sweep completed 46. Ten due captures committed within 19 seconds,
  and the ten frozen paper decisions are three trades and seven passes. Trace
  the two paper-evidence timeouts to exact windows and determine their effect.
  Resume confirmed pre-dispatch storage interruptions from accepted progress
  under existing budget and settlement rules.
- The signed-in tab initially showed a 7:39 PM board when revisited around
  8:32 PM and caught up automatically. Four protected windows served a prior
  board briefly, and a Market Coverage request returned 503. Verify wake,
  reconnect and retry in the normal UI and address the read timeout.
- Odds-history staging recorded 26,981 additional skips between the first and
  last detailed samples. Reconcile recoverable gaps against exact originals.
  Two passes deferred reclaim, then the 8:37 PM pass removed 89 verified market
  bodies and released 33,148,639 accounted bytes. At 9:13 PM SQL still showed
  zero completed vacuum markers for those 89. Verify physical reuse and prove
  the archive queue drains during representative operation. At cutoff 1,296
  market bodies were awaiting export.

Deliver this as one engineering assignment through the guarded hosted rollout.
Keep current collection budgets, Stop and pause controls, historical evidence,
and accounting intact. Continue every independent task under existing approvals.
Document only concrete gaps that still require private fee evidence, new spend,
or an explicit change in retention policy.

## SportsGameOdds storage recovery and retention

On December 14 the hosted 1:20 PM Eastern monitor completed part of its scope
and hit `research_retention_capacity`. The following scheduled runs returned
zero events through 4:50 PM Eastern. The displayed 1:50 PM receipt came from
a one-event T−10 response that failed persistence. Hosted status was still
stale at 4:58 PM Eastern. From November 30 through this incident, hosted run
history records 57 scheduled monitor runs with this reason across six dates.

The measured 64 MiB ordinary intake reserve had 2,467,905 bytes available for
a 2,468,224-byte page reservation. Including protected checkpoint commitments,
the shared logical allowance was about 56 MiB over its limit. The physical SQL
allowance still had about 360 MiB under its 4.5 GiB ceiling and the server
filesystem had about 13 GiB free. Recheck all three limits before recovery.
The recorded baseline is local `main` and hosted web at `cebdbd4e`, hosted
collector and archive at `6da8c11b`, and schema `147_pregame_clock.sql`.

The lead owns one assignment with two delivery checkpoints.

1. Restore hosted collection under measured logical, physical SQL and disk
   allowances. Trace a normal scheduled SGO request through an accepted
   receipt, committed reference prices and the owner-facing read. Preserve
   existing source controls, account limits, holds and experiment history.
2. Give live intake and due T−10 captures protected capacity, with optional
   research yielding under pressure. Reclaim eligible PostgreSQL history in
   verified, replayable batches, including historical reader cutover before
   any reclaim. Check the separate original-response stores and include their
   bounds in the storage lifecycle. Report committed quote freshness, the
   specific capacity blocker and archive backlog in Settings. Exercise full
   research, archive interruption and restart, due T−10 persistence, exact
   historical replay and a reclaim cycle in disposable integration before
   following a scheduled refresh, eligible checkpoint and archive cycle on
   the installed release.

Use the [storage ownership contract](../../storage-ownership.md),
[archive verification](../../odds-archive-operations.md) and
[hosted release runbook](../../hetzner.md). Record the implementation and
verified outcome here. Recovery and implementation were pending at the
read-only 4:58 PM Eastern hosted check.

### Recovery preflight at 5:41 PM Eastern

Installed revisions and schema matched the baseline. The 5:20 PM scheduled
Monitor reported zero events and `research_retention_capacity`. The latest
accepted ordinary receipt was at 1:21:14 PM Eastern. Dispatch was enabled and
the runtime reported no global Stop or source pauses.

| Meter | Measured before recovery | Managed recovery allocation |
| --- | ---: | ---: |
| Ordinary metadata headroom, with zero active page leases | 2,467,905 B | 36,022,337 B at the same footprint |
| Ordinary page and lease reservation | 2,468,224 B | Same |
| Shared logical usage before held and future obligations | 2,657,176,369 B | Cap raised from 2,632 to 2,728 MiB |
| Shared reservations and additional eligible commitments | 80,123,904 B held + 81,002,496 B additional | 42,212,559 B unreserved after both at the same footprint |
| Durable PostgreSQL usage | 4,403,977,239 B of 4.5 GiB | 4.75 GiB |
| Original ordinary bodies | 16,384 entries, 98,332,749 compressed B | 32,768 entries and 224 MiB |
| Original T−10 bodies | 115 entries, 3,982,971 compressed B | 4,096 entries and 256 MiB, unchanged |

The busiest recent SQL metadata day used 8,582,411 estimated bytes. The
ordinary store recorded 19,263 count-cap gaps, with a busy day of 4,093
receipts and 28,463,573 bytes before the cap. The protected store had no
recorded gaps. Both their paths, the database including WAL, archive and
working staging, and the backup spool and migration directories share
the root device. It had 13,305,806,848 bytes available. WAL already used
654,323,712 bytes and the odds archive occupied 3,055,554,560 bytes with
zero staged odds bytes. The online backup preflight required 10,764,498,967
bytes. The two verified on-host rollback copies were 2,100,891,454 and
2,176,868,757 bytes. The recovery release has no migration workspace
requirement. Recheck the shared disk before schema maintenance.

At the existing three-times SQL admission estimate, the captured slate's
held and future storage would use 482,082,816 bytes and previously exceed
the durable cap by 62,610,455 bytes including the fixed allowance. The
new cap leaves about 196 MiB after those commitments. The backup margin
is about 2.54 GB before future writes. The immediate evidence stops at
one normal scheduled dispatch joined to accepted membership, committed
quotes, and the authenticated Markets or Games view and Market Coverage,
with continued Kalshi, Polymarket US and Novig pricing.

### Ordinary collection restored

[CI and release 49411662525](https://github.com/dock108dev/predict/actions/runs/49411662525)
installed `ebda14edae0589d6f545cb54028870f2502188c2` on web, collector and
archive. All three were healthy on schema `147_pregame_clock.sql`. Managed
Compose and the shipped application use the recovery allowances above.
The 5:49 PM sample measured 36,010,110 bytes of ordinary metadata
headroom, 36,754,758 shared bytes after commitments, and 188,277,737
durable SQL bytes after the full projected slate. The preceding outages
and original-response gaps remain in their existing ledgers.

The 5:50 PM Eastern scheduled Monitor accepted the Steelers at Jaguars
page at 5:50:03.062267 PM. Pull `2d08c244-8753-43d3-b473-c196066c0745`,
attempt `07470211-f2b6-4f3c-b768-040c9d615310` and original digest
`7bcec2f244c2323b61169f189f64382352c63e572f6bea1e16d787cb7f74a815`
agree on the event and receipt clock. The original verified. PostgreSQL
committed the BetMGM moneyline at Jaguars −250 and Steelers +210. The exact
Kalshi moneyline calculation cited both quote revisions and the same
physical receipt. Signed-in Games reopened the matchup with its BetMGM
reference, and Market Coverage displayed Kalshi, Polymarket US and Novig.
The 5:52 PM SQL sample measured 2,140, 2,434 and 2,666 current eligible
offers from those venues, respectively, with publication timestamps in
the preceding five seconds. The first observed monitor run had accepted
seven ordinary pages by that sample and ultimately completed 33 events.
The existing outcome retry processed four incident tasks that had never
dispatched, with one provider attempt each. Existing paid attempts and
unresolved charges were left on their original ledger records. Evidence is
retained under `.local/sgo-storage-20261214/`.

### Permanent admission and retention

Ordinary pages and due T−10 captures now use physical admission
independently of the accumulated logical research allowance. The ordinary
owner funds its one in-flight page under the existing serialized provider
request contract. Due claims fund overlapping commitments and retain a
physical refusal on the pending task through its deadline. Optional saves
and odds staging leave physical runway for the scheduled capture forecast.
The Monitor also continues when odds staging reaches its limit. Archive
staging records any resulting coverage gaps.

The first reclaim target is the compressed normalized market body store.
The hosted inventory had 1,578 bodies, 714,254,579 charged bytes and a
largest body allocation of 1,728,064 bytes. The pilot keeps the pull, scope,
receipt and audit rows in SQL, and puts the exact body on an indexed,
content-addressed path with a verified R2 copy. The original-response
stores have a separate archive and hash lookup. The frozen experiment
DAG, grades and decisions keep their existing relational links. The DAG
had 975,516,111 logical blob bytes at inventory and remains an online
storage exposure. Revisit that separate owner if verified market reclaim
and physical reuse cease to cover continued growth.

Disposable PostgreSQL proved that reading the same saved market and
receipt produces the same records after reclaim, and that fresh comparable
inserts reuse the vacuumed TOAST allocation. The checked replay includes
a corrupt pack, a crash before acknowledgement, an interrupted reclaim,
and duplicate retry. A separate incident-pressure rehearsal reproduced the
319-byte ordinary reserve shortfall and full logical allowance. An ordinary
page and two overlapping captures committed, the captures shared one paid
attempt, and an optional research record deferred. The physical-capacity
refusal rehearsal left the existing pending capture and its hold intact.

[Guarded CI and deployment 49418620294](https://github.com/dock108dev/predict/actions/runs/49418620294)
installed `d16d838577544278de9f6920f888ccfb4fe431d1` on web, collector, and
archive. All three were healthy on `148_market_evidence_archive.sql`,
digest `1d964fb4bd034200c45eb69087fa7a1387e2f998598dda805f5b54606e9e698e`.
The checked lanes passed 1,274 portable, 263 PostgreSQL, and 97 browser
tests. [CodeQL](https://github.com/dock108dev/predict/actions/runs/49418620397)
passed. The fresh guarded backup was 2,273,119,712 bytes locally, and its
encrypted R2 copy and checksum verified. The database and backup spool
share the root filesystem. At installed sampling it had 11,004,555,264
bytes free against the daily preflight of 10,807,810,071 bytes before
the scheduled uploader's transient encrypted spool.

At 6:31 PM Eastern the collector had only 158,282 shared logical bytes
left after the existing eligible capture commitments. The ordinary
reference owner still committed its scheduled Kennesaw State at Tulsa
moneyline refresh, with BetMGM −210 at 6:31:16.741487 PM. Pull
`38a298c2-5880-4ec7-a388-34632b31358c`, attempt
`269112e9-b7bd-49b3-85ad-4a6eb347ec1b`, and original digest
`4fbdb0bcca9f62dfe6b61aa8ae77a1317ddc94b8eb9121e687ff603c6b280372`
match signed-in Games and its receipt audit. Kalshi, Novig and
Polymarket US all published. At 390 and 1,360 pixels, Settings and
Market Coverage showed the separate committed quote and HTTP response
clocks. Administration showed both collection runways and the archive
queue. At 6:38 PM it showed a PostgreSQL limit on optional saves and
storage available for ordinary intake and due captures.

The first normalized pack contains 118 bodies and 33,243,481 charged
bytes from November 23–24. R2 returned and verified the 33,257,784-byte
pack `27b468e1f5c0d023770c44f401c3900f2b6ff884089bc7c95a0b22f68636860b`.
A separate restore of that object verified all 118 bodies. It includes
the Memphis Grizzlies at Charlotte Hornets saved moneyline with eight
quotes, pull `808ab38b-ab86-4f13-a65f-42708e7dafea`. Its exact body digest
is `9505ca7c9de04b873ae6e9225faa230c7e71eb7cf575c5b77973955d8325da38`.

### Hosted T−10 and first reclaim

At 6:48 PM both live lanes had runway while optional saves were physically
blocked. The ordinary lease used 2,468,096 bytes, seven immediately due
members had 43,253,760 bytes of protected capacity, and SQL had 455,706,473
bytes left after the immediate commitments. At the naturally due 6:50 PM
window all seven captures committed 8.561 to 28.443 seconds after target,
within their 60-second deadline. Three NBA, three NCAAB and one NHL game
shared provider attempt `2bd82fb6-6223-4e37-b11d-fc00fe5d8a9d`, one
resolved seven-credit charge and original response digest
`44a1e935d2c8e8dc0f2bb937bb6226d2359005ea9cbd27d4b9471db29bb68df7`.
All seven checkpoint receipts verified against their stored originals.
All seven holds settled to zero. The pre-window holds, request, SQL
commits and settlement are retained in the incident evidence.

At 6:52 PM the verified 118-body pack retired its online bodies and
released all 33,243,481 charged bytes. An existing SQL reader kept the
deleted versions visible to the first vacuum. At 6:55 PM a bounded retry
removed 16,697 dead TOAST tuples. PostgreSQL's estimated reusable TOAST
space went from 1,628,892 to 36,296,576 bytes, gaining 34,667,684 bytes.
Disposable PostgreSQL also proved equivalent new bodies reuse that space.
The uploader now keeps physical cleanup pending until the heap and TOAST
vacuum statistics advance and report zero dead tuples. A separate
disposable PostgreSQL 16 run kept a real repeatable-read transaction open
through the first vacuum and proved the next pass records completion
after that snapshot closes.

The original-response paths separately restored 512 ordinary and 108
protected bodies from R2 by exact digest, then released 2,884,079 and
3,879,813 compressed hot bytes. After reclaim, signed-in Data downloaded
both a cold ordinary receipt and a cold protected receipt, with the same
IDs and exact SHA-256. The ordinary receipt was the saved Memphis at
Charlotte witness. Its normal market detail, exact offer export, pull
receipt and Audit remained identical. A separate frozen paper decision,
its graded trade and its replay/export matched the pre-reclaim results
and record digests. Export clock and live retention totals were excluded
from the equality check. T−10 originals and frozen grades remain intact.

The outgoing migration dump verified in R2 before local rotation removed
the older 2,176,868,757-byte verified rollback copy. The two newest rollback
copies remain, and the shared working and backup filesystem returned to
13,082,865,664 bytes free at 6:42 PM. Removing online bodies reuses SQL
pages. The verified local archive mirror continues to use filesystem space.

[Follow-up CI and release 49424275215](https://github.com/dock108dev/predict/actions/runs/49424275215)
installed web and the host-side uploader from
`99ee4eab3fa829769c806f5c53b59866f05625e3`. Collector and odds archive
reused their verified `d16d838577544278de9f6920f888ccfb4fe431d1` images.
Each role was healthy. The installed revision and SHA-256 for schema 148
matched the guarded release. The follow-up check passed 305 tests. At
6:59 PM, the running collector had committed three exact ordinary pages
since 6:55 PM. The published books still carried 2,144 Kalshi, 2,436
Polymarket US, and 2,678 Novig offers within their book validity window.

Both evidence lanes and reclaim are enabled on the existing hourly R2
timer. The 6:59 PM run through the updated uploader verified and reclaimed
another 110 bodies and 33,309,834 charged bytes in batch
`4de944fd7cc1802c1b83a06006607b8e6743d4160b40634a77f55389197fe3ba`.
That pass recorded physical cleanup as pending while 16,835 dead heap
and TOAST tuples remained visible to earlier SQL snapshots. At 7:00 PM
the uploader retried the same verified batch, reported zero newly reclaimed
rows and bytes, and marked its physical cleanup complete with zero dead
tuples remaining. Normal provider dispatch and book publication continued.

Hosted recovery and permanent rollout are verified. The remaining storage
exposures are the online frozen DAG, graded records, audit and pull manifests,
and the verified local mirrors. The two observed cycles establish safe
ongoing retirement and reusable SQL space for market bodies. They do not
establish long-term net headroom across a sustained busy schedule. The
physical SQL guard, backup floor and operator Stop controls remain in force.
Earlier missing originals and missed T−10 windows keep their recorded
dispositions. No retention window, charge ceiling, or host allocation was
expanded beyond the recovery allowances above.

## December 13 results recovery and worker isolation

The hosted preflight found 165 recent outcomes refused before dispatch.
They covered NCAAB, NBA, NHL, NCAAF, and NFL, and included 27 paper
games. The collector now returns an eligible never-dispatched outcome to
its normal lane after storage recovers. Games with saved tickets go first.
The recovery uses one final slot and keeps each source and storage guard.

Hosted missed decisions included SQLite write-lock timeouts at the paper
journal guard. The paper worker now checks the selected revision before
taking that reservation, rereads placed bets under the guard, and gives a
brief SQL authority conflict one fresh recheck. The T−10 trail identifies
which authority prevented the commit. Existing ticket and kickoff rules
still govern the decision.

A venue catalog publication exception formerly escaped the discovery
task group and could cancel peer work. Publication errors now stay with
the affected venue, with catalog reasons and stage in collector status.
Recoverable worker failures continue after the existing cooldown. The
historical blank-board incident still lacks a retained first-cause receipt.

## December 13 venue recovery and Audit navigation

The hosted Dashboard had zero Kalshi and Polymarket US price rows with
dispatch running and neither source paused. The Dashboard collector last
confirmed Kalshi on December 12 at 3:23 PM Eastern and Polymarket US on
December 13 at 12:59 PM Eastern. Both public catalogs returned fresh inventory
from a separate bounded read on the same host. A collector-only restart on
the installed revision restored exact prices through the ordinary Dashboard
API. At 6:44 PM Eastern, PostgreSQL had 372 priced Kalshi and 158 priced
Polymarket US selections with fresh accepted clocks. The failure inside the
previous collector remains unresolved. Its status exposed empty inventory
and generic discovery retries without the specific catalog disposition.

The shared navigation now exposes Audit and Settings on desktop and phone.
The audit displays incoming receipt counts and outcomes, then opens a stage
view for transport, parsing, working admission and publication. Exact IDs,
saved revisions, evidence gaps, and the original export remain available.

## December 11 cleanup and verification

The cleanup removed orjson from native reconstruction and comparison
snapshot storage after the locked release failed the dependency audit.
Native book seals still use the existing confirmation owner. New comparison
projections use exact gzip JSON, and existing `PJ1` and LZMA snapshots remain
readable. Both regenerated lock surfaces passed the vulnerability audit.

Receipt-audit backend changes now select API, disposable PostgreSQL and
browser cases in focused validation. CI reports point to the executed receipt
retry and stale-price cases, with a check that both report catalogs name
existing tests. The storage-pressure restart test now
reaches the shutdown and recovery sequence and checks the exact reservation
on the claimed game plus the scheduler's shared allowance. Foreground
Dashboard instrumentation records a response revision only when its quote
control intersects the viewport. The previous browser code included the
collapsed alternate and offscreen quote in the same test.

The local app was restarted on port 8786. The repository changes are local.
The hosted baseline remains [CI for `d1c11efe`](https://github.com/dock108dev/predict/actions/runs/48914382288).

The offline suite and three focused replays accounted for 4,573 passing test
cases. The nine cases that require PostgreSQL passed in its disposable lane.
The original sweep retains failures from two altered oracle fixtures and a
stale Dashboard test. The replays verify the original fixture digests and the
publication branch after isolating the mocked listener. The CI tooling suite
passed 274 cases, with its Linux descriptor check skipped on macOS.

| Flow | Evidence from this pass | Remaining boundary |
| --- | --- | --- |
| Dashboard, Follow, Data | One sportsbook change and withdrawal replay joined the receipt to the current offer and saved historical revision. Desktop and phone tests excluded offscreen and collapsed quotes from foreground delivery evidence. | A natural slate and a durable join through provider retries and coalesced notices. |
| Receipt audit | Chromium opened the audit from Settings and exported the exact displayed bytes at both widths. Disposable SQL proved separate attempts for identical and malformed responses. | A replay that joins each applicable upstream attempt and downstream browser consumption path. |
| Paper and controls | Disposable tests traced a committed paper decision into Experiments and a collector restart through the claimed storage reservation, source pause, Stop, and SQLite ledger. | A naturally qualifying trade and a naturally skewed kickoff. |
| Saved comparisons | PostgreSQL publication, pruning and leases passed with the exact gzip codec. A retained `PJ1` fixture reopened and the new wheel installed in a fresh environment. | Hosted rollout and full-slate throughput with the new runtime image. |

Dashboard schedule grouping now lives in `native_trading_schedule.py`, shared
by the live reader and the saved worktable. The remaining large Dashboard and
collector modules retain the existing request and synchronization lifecycles.
A useful next structural boundary is to separate SQL-backed browser journeys
from routed fixture-only journeys in `test_dashboard_workspace.py`, with the
test selectors updated alongside the split.

## December 11 Dashboard publication under a full slate

At 8:30 PM Eastern the signed-in Dashboard was serving a board about 90
seconds old while new fee-inclusive calculations were reaching PostgreSQL.
The all-slate eligibility statement repeatedly hit its 10-second budget.
A live plan expanded the same Novig confirmation lookup nearly 12,000 times.

The publisher fixes offer membership inside one read-only repeatable-read
transaction and reads it in batches of at most 1,536 offer heads. It reads
the Novig confirmation and row evidence from the snapshot already joined
for eligibility, then checks distinct sportsbook input sets on that same
transaction. The completed board still owns sorting, paging and venue
counts. Tests exercise a Novig interruption across separate head batches
and confirm it leaves the Kalshi peer and saved evidence intact.

On the 8:39 PM Eastern hosted read-only comparison, the previous eligibility
statement timed out. The candidate completed all 13,884 offers and its
slowest head batch took 2.9 seconds. The worktable publishes only after the
complete read succeeds.

## December 11 full-slate fee inputs

The stored 24-hour slate had 2,146 active Kalshi offers and 2,960 active
Polymarket US offers. Neither venue had a calculated EV. Of those offers,
238 Kalshi and 272 Polymarket US already had fair odds and a fee rejection.
The Kalshi fee product had been in review since December 2 and Polymarket
US since December 8 Eastern. Novig continued publishing calculated EV.

Kalshi added direct-account guidance to the rounding page and added site
metadata before the article. The worker recognizes the reviewed article
and still checks current series and event fee metadata. Polymarket US
changed combo and deposit terms. Its published standard rates and
straight-trade rules matched the December 8 review exactly. Predict now
checks that straight-trade section and retains the full document receipt.
A change to the reviewed straight or rounding rules still requires review.

The 6:50 PM sportsbook discovery run waited for protected captures and
admitted 15 events. At 6:59:53 PM a concurrent diagnostic dictionary update
failed the status snapshot and restarted the collector. The recorded
source controls showed dispatch enabled with zero source pauses. The
heartbeat now retains the previous complete diagnostic snapshot when a
concurrent mutation prevents a copy and retries on its next tick.

Fresh Kalshi rows exposed a second, narrower gap after the fee review
cleared. The men's college basketball winner series still resolved through
an old achievement-contract pointer. The exact retained series response
and the current Kalshi series metadata point to the basketball winner
rules. The scoring manifest now carries the reviewed full-game series
evidence and its overtime scope.

## December 11 Upcoming markets warnings and missing reference odds

At 6:11 PM Eastern the board showed a Novig delay and missing fair odds for
Rangers–Red Wings. The working tables had exchange offers for the game but
no SportsGameOdds occurrence. The 5:50 PM discovery run had accepted four
events before a request already in flight ended the run ahead of NHL.
The 6:20 PM scheduled run stored the exact game, and the signed-in phone
board showed Rangers +119 and Detroit −118 fair odds. At 6:21 PM the old
collector still briefly warned about Novig while it was publishing books.
Its warning used the start of the read turn even though the latest
publication was only 29 seconds old.

An ordinary discovery page now waits on pre-dispatch request contention
and protected T−10 work, keeping its original cursor and slot deadline.
The existing account and storage admission still govern each dispatch.
Dashboard feed health uses recent transport and publication progress when
checking for a stalled turn. A recent response with overdue price
admission is a processing delay and does not interrupt all Novig books.
Upcoming markets requires a sustained collector problem and no qualified
stored prices in scope before raising a collection banner. The ranking
summary leaves pricing and EV exclusions to the individual offer evidence.
The sportsbook status link describes the references available in Predict,
and individual offers keep their dated-reference labels.

## December 11 SportsGameOdds usage block

At 5:00 PM Eastern the authenticated account endpoint reported 0 of 100,000
monthly objects and supplied no reset timestamp. The last reconciled reading
was 91,540. The final paid request returned three events and brought the local
settled floor to 91,543. The 160 interrupted reservations covering 194 objects
remain outstanding. The hosted collector checked usage each minute with
dispatch enabled and no Stop or source pause. The signed-in Dashboard at
390 and 1,360 px showed the December 10 3:47:48 PM Eastern last valid receipt.

The collector retries the usage meter and can resume once it reconciles the
active window or verifies a reset under the existing contract. The configured
two-reading recovery window opens December 12 at midnight Eastern. That date
is a local billing estimate. A disposable restart replay with the observed
counts reproduced a stale blocked diagnostic after the ledger had verified a
reset. The worker now clears that specific block on successful reconciliation,
before the next event request. The live board still requires a fresh exact-line
receipt to calculate fair odds and EV.

The November 11 Rookie ledger already records settled usage at 11:53:14 AM
Eastern. The provider's documented 30-day window therefore puts the latest
first-use estimate on December 11. Two authenticated zero readings at
5:14:27 PM and 5:15:29 PM met the existing reset guard against that estimate.
The one-time reconciliation opened a new window while retaining the 5,000
object reserve, all 160 interrupted reservations, and the three sampled
frozen records. The collector reported account admission ready at 5:15:40 PM.
The signed-in phone advanced from blocked to stale while awaiting an ordinary
receipt. The ledger now rejects overlapping zero-read recovery windows so
the former estimate cannot open a second window for the same cycle.
[Provider quota policy](https://sportsgameodds.com/docs/faq)

## December 11 earliest confirmed pregame start

For a confirmed matchup with reported starts up to 15 minutes apart, the
collector uses the earliest start to schedule the protected T−10 capture.
Paper opens its decision window at the same T−10 and closes it at that start.
The timing match uses ordered team roles, league and game number. Sportsbook
odds lookup and grading keep the original source event and start. Later
observations for that occurrence cannot move the clock back or reopen a
frozen decision. A game with no SportsGameOdds occurrence still shows its
venue schedule and has no sportsbook T−10 capture.

## December 11 Dashboard kickoff tolerance

The hosted schedule showed Spurs–Celtics at both 8:00 PM and 8:05 PM Eastern.
The teams and league agreed. The Dashboard now groups schedule rows for the
same verified home and away teams and game number when the earliest and latest
reported kickoffs are no more than 15 minutes apart. It displays the linked
sportsbook schedule time when available and the earliest reported time
otherwise. Each source record keeps its original time for offer coverage.
The grouping test covers the exact 15-minute boundary, a 16-minute rematch
that could chain through an intermediate row, a numbered doubleheader,
reversed home and away, and an unresolved team.

## December 11 Dashboard fallback expiry and schedule display

The attached iPhone screenshot was captured December 10 at 10:32 AM Eastern
and showed the previous evening's board. This predates the uninterrupted
publisher installed that afternoon. On December 11 the signed-in 390 px WebKit
baseline read a board built 3.8 seconds earlier. It still listed 113 schedule
entries and treated all 113 as missing venue offers. Lamar–Oregon State appeared
three times, and Grand Canyon–Memphis appeared four times. The native sources
had exact team roles and start times. Kalshi also recorded a shared occurrence
across its moneyline, spread, and total event IDs.

The Dashboard groups schedule entries by the stored team roles and exact
kickoff and honors the retained Novig event link at that same kickoff. The
December 10 SportsGameOdds frame supplies Lamar–Portland's roles and exact
Novig event link. A replay with those retained facts reduces the abbreviated
and full titles to one entry with the actual T−10 trail. It preserves rematches
and numbered games. Coverage uses the actual source event ID and kickoff
behind each offer, so an occurrence represented by a native book leaves the
schedule-only list. Financial matching continues to use the existing exact
offer, book, and reference identities.

Installed phone WebKit exposed a second case. A Novig market could label the
same game “Grand Canyon at MEM” while the event resource already said
“Grand Canyon @ Memphis.” The collector now retains the resolved full names
for the schedule when both team roles resolve and any known market role
agrees. It keeps the original market labels, participant IDs, and sizing
inputs. The same catalog read supplies the full names.
The Miami–High Point witness uses Novig's “Miami Ohio” spelling. The
schedule projects it to the existing Miami (OH) identity. The official
[Miami game center](https://miamiredhawks.com/game-center/21094) confirms
the same December 12 opponent and start time.
When the first Miami heads refreshed, sixteen carried the resolved name while
older heads still carried the abbreviation. The schedule now takes the latest
committed record for the event so it can use the first eligible newer witness.

The publisher keeps the existing 30-second refresh status and enforces its
existing 150-second prepared Dashboard lifetime on live fallbacks. A newer
GET cannot extend an expired board. A cold browser receives a waiting state.
An open tab also removes expired rows and schedule entries while offline and
adopts the next successful publication on the same page. The expiry check
does not modify retained views.

## December 11 Novig transport recovery

The 8:01 AM Eastern Dashboard showed the Denver–UTSA Novig moneyline last
received at 12:11:02 AM. PostgreSQL matched Denver +133 and UTSA −138 exactly.
The collector kept scheduling reads, but dispatched requests expired without
HTTP headers and other selected books missed dispatch. From the same running
container, a fresh client read the exact event, book, and catalog in 126–304 ms.
The collector process held 101 peer-closed sockets to the Novig endpoint.

A collector-only restart recovered ordinary receipt and publication activity.
The exact 8:05:53 AM book stored Denver +115 and UTSA −117. At 8:07 AM
signed-in 1,360 px and 390 px Chromium showed both updated prices from the
8:06:52 AM receipt. The 160 unresolved SportsGameOdds reservations covering
194 credits and the sampled frozen decisions matched their existing records.
The collection controls reported dispatch enabled with no Stop or source pause.

The Novig HTTP task now owns its deadline through transport cleanup. A reader
still returns on its own cutoff. An abandoned queued read checks that a reader
is still waiting before dispatch, and shutdown joins the outstanding HTTP
work. A one-connection HTTP/1.1 regression reproduced a second request timing
out after the first reader cancelled cleanup. With the fix, the socket closes
and the next request succeeds. The local selected gate passed 476 portable and
39 PostgreSQL cases.

SportsGameOdds still reports zero monthly usage with no reset timestamp. The
last accepted ledger meter was 91,540 of 100,000. The configured December 12
Eastern window permits the existing two-reading recovery only when its
reservation checks also pass. A reconciled provider meter can independently
unblock dispatch. Until current exact-line sportsbook inputs arrive, the
Denver–UTSA rows can display Novig asks while fair odds and EV stay unavailable.

## December 10 data-flow repair and Admin audit preparation

**Active assignment.** At the December 10 baseline, local `main` and hosted
web, collector and archive were `4a678b52d64afd7f1aed9e3f90baec1ee2c6d05c`.
The hosted database was at schema 145. The three containers were healthy.
[Installed release](https://github.com/dock108dev/predict/actions/runs/48405861458)

- At 10:32 AM Eastern the phone displayed the December 9 7:51 PM board.
  PostgreSQL retained a Polymarket US revision for the same upcoming horizon
  at 10:32:41 AM. The default worktable stops rebuilding after 60 seconds
  without a read. With a controlled clock, the first GET after simulated
  overnight idle returned the original frame and woke a new build. A separate
  hosted probe served an aged frame before observing a newer version about
  17 seconds after its first response.
- At 12:49 PM Eastern the hosted first page contained 50 ranked Novig offers
  last confirmed 14h34m to 14h39m earlier. Buffalo −1.5 at +257 and Nashville
  −1.5 at +120 were first and second. Nashville's EV recalculated at 11:53 AM
  using the 10:12 PM Novig ask. Novig's last accepted Dashboard receipt was
  December 9 at 10:15:52 PM. The collector reported `venue_receipt_overdue`,
  discovery timeouts and turns ending before dispatch. The cause of the
  underlying request timeouts remains to be traced. Kalshi and Polymarket US
  continued receiving. The aged-board banner took precedence over the feed
  warning.

Deliver the operational fixes first. Trace the Novig request from due time
through dispatch, transport, validation and SQL admission, and repair the first
proven controllable failure while keeping the existing budgets and controls.
When the source cannot confirm continuity, preserve dated evidence and withhold
actionable rank, current size and current EV cues until the exact offer is
confirmed. Verify the Dashboard, Data and Follow against that evidence. Check
the existing paper read and commit rules independently. Make default publication
advance with no viewers, keeping protected capture priority and measuring cost
on a representative slate.

Audit both routine and exception paths from receipt through a committed exact
offer and the consuming screen or decision. Use the existing receipt index,
current heads, worker health and T−10 trail. Capture operational timings,
first missing stage, exact identifiers, coverage and retained evidence gaps in
a bounded, read-only report that a later Admin screen can consume. Deliver the
runner, report contract and screen wiring plan in this assignment. The Admin
screen itself is the following assignment.

Close with matched PostgreSQL and desktop/phone checks, a scoped performance
comparison, exact local and installed revisions, guarded CI evidence and an
observed normal hosted window. Account for unavailable upstream inputs and
unwitnessed branches in the closeout. Keep observed price, calculation,
publication, and eligibility clocks distinct, and preserve Stop, source pauses,
accounting holds and frozen decisions. Carry forward the
[95% within ten seconds Dashboard delivery objective](#active-assignment-deliver-95-of-eligible-dashboard-updates-within-ten-seconds)
for eligible material SportsGameOdds updates. Measure Follow separately.

### Local operational replay

The assigned baseline still reported Novig stalled at the 1:58 PM Eastern
check. Kalshi and Polymarket US were receiving and collection was running with
no global Stop or source pauses. The old three-market scheduling defect had
already been repaired at this revision. One live turn showed a dispatched
request with no newly accepted response. The baseline retained its last
successful detail writes with exact receipt and commit clocks. The outage's
transport cause was still unresolved. Reusing unexpired exact phase and
identity evidence lets an ordinary selected book dispatch without repeating
both metadata reads. Expired evidence still takes the discovery path, and the
protected and final-pregame reads keep priority. A compact clock trail now
separates selected, dispatched, no observed response, parsed, and committed.

The outage replay now preserves both recorded offers and the sportsbook
revaluation, removes both from actionable rank, and blocks current Follow,
Data, and paper sizing for those revisions. The healthy peer retains rank.
Only an exact newer confirmation restores the first offer, and a confirmed
empty response removes its usable size. The interruption watermark survives a
collector restart and the paper writer locks the runtime row while it checks
that authority. The adjacent paper fixture rejects a concurrent withdrawal.

The baseline worktable took 35.4 seconds for 8,308 upcoming groups at the
hosted afternoon check. Eligibility used 10.3 seconds, valuation 13.2 seconds,
and presentation 9.6 seconds. A separate build reached its SQL deadline.
The successor listens for material commits at web startup, batches wakeups,
and reconciles periodically and at the next sporting cutoff. Unchanged
confirmations can be reconciled without a build per receipt. An independent
availability read keeps a Novig interruption visible on the retained page
while a protected capture defers a build. The publication carries its SQL
ordering clock separately from board build and response times.

Local checks passed 66 PostgreSQL cases and eight subtests, including
the previously repaired paid response with a refused research save, the new
outage and empty-book replay, and the paper commit race. The reader and
the Admin wiring plan are in the [report contract](../../contracts/predict-admin-1.md#data-flow-audit-runner).

### Matched and installed observations

The matched disposable PostgreSQL 16 slate held 1,592 current heads and 9,574
retained snapshots. Five builds on each revision included one build alongside a
64-offer normal writer commit. Median and worst board builds were 492 and
608 ms at the baseline and 469 and 588 ms for the candidate. Both runs
committed all 64 offers. The candidate withheld the interrupted Novig ranks.
This slate concentrates many offers in a few games, so its timings describe the
fixture. In a separate disposable app run, a real publication replaced the
recorded +300 price with +213 while the Publisher's idle clock advanced 61
seconds. The first Dashboard GET returned that revision with zero provider
requests and zero scheduled calculations.

Guarded release `ad7d7715445a3e90f9d617ab619bc97027047d33` applied no schema
change and installed on healthy web, collector, and archive. The selected lanes
passed 544 portable, 156 PostgreSQL, and 72 browser tests. CodeQL passed.
[Guarded release](https://github.com/dock108dev/predict/actions/runs/48625709831)
· [CodeQL](https://github.com/dock108dev/predict/actions/runs/48625709631)

Two saved boards observed 69.8 seconds apart advanced while the verification
browser sessions were closed. Committed SQL advanced in that interval. Phone
and desktop first opened the same server-published board at 2:22 PM Eastern.
It contained 50 inspectable rows and no rankable offers at that read. A second
signed-in journey opened exact Polymarket US Follow and Data Upcoming views
at both widths. Follow retained the 52¢ price and reported unreviewed current
terms. All browser reports showed zero provider requests, and unsigned access
returned 401. Browser response-to-visible observations were 39–44 ms for the
Dashboard and 14–19 ms for Follow. These clocks start after the browser receives
the response.

Novig accepted new books after restart, then stalled and resumed again. On 24
dispatched attempts with a response, median HTTP was 128 ms and worst was
476 ms. Across 12 retained detailed writes, validation median and worst were
1.7 and 7.5 ms. Ordered queue wait was 2.08 seconds median and 11.01 seconds
worst. Publication and commit took 525 ms median and 695 ms worst. The 11-second
witness already had a valid response before the delay. The original overnight
timeout cause cannot be identified from the surviving trace.

The baseline server build took 35.4 seconds on 8,308 groups. Installed builds
observed on the busy slate took 20.8–27.3 seconds. The hosted samples used
different slates and do not establish a matched speedup. The one joined
SportsGameOdds receipt contributed ten sampled offer revisions about 4.60 seconds
later. Six matched rows had no qualifying calculation and four were unresolved
at matching. Two observed paid responses accounted for three credits each with
an independent `working_surface_only` research disposition. There was no
eligible receipt-to-visible sample to use as a live percentile. The existing
95%-within-ten-seconds objective remains open. The original Mercer trade, USC
pass, and 160 prior interrupted accounting reservations with 194 credits of
exposure matched the pre-release records. Stop and the source pause list stayed
unchanged.

The combined audit fixture joined a stored offer, its saved landing frame and a
foreground operation. It also reproduced stale-board, confirmed-stall and
missing-evidence reports, verified stable redacted JSON, and checked that
snapshot counts, paper decisions and runtime authority did not change. The
first installed SportsGameOdds audit exposed a mixed retained/missing digest
lookup. The correction filters absent identifiers before sorting, with a
portable regression. A repeat audit returned bounded accounting and research
sections. A wide offer-section query reached its existing Admin time bound;
a 26-second receipt window returned the exact working revisions.

## December 7 ordinary odds delivery and T−10 audit follow-up

The owner requested a lead engineer audit and ranked implementation, cleanup,
and enhancement recommendations. T−10 is the paper experiment's decision time.
The experiment reads the ordinary committed odds used by the boards.

The December 7 read-only production watch covered six decision times and 27
games. Twenty-five missed the decision window and two reached it with
insufficient evidence. The research guard refused 26 saved captures. The
one-hour trace identified 376 sampled receipt-to-publication pairs beyond one
second before commit, including a Nets–Bulls refresh at 13.555 seconds from
receipt to observed commit. Four research captures in that hour required a
combined 28 MiB of additional reservations. The live board peaked at 244 MiB
of its 512 MiB allocation.

Start with `.local/t10-evening-20261207.P0ZVlg/incident-review.md`,
`.local/t10-evening-20261207.P0ZVlg/hourly-trace/report.md`, and
`.local/t10-evening-20261207.P0ZVlg/checkpoints.md`. The watch ended at
9:38 PM Eastern with hosted collection healthy. Local and hosted web were
at `879f3c2a` at the watch baseline, with collector/archive at `c5e1ce01`
and schema 143. Confirm current revisions before comparing results.

The lead audit retained its findings in
`.local/predict-lead-audit-20261207.6aYxRf/`. The first implementation assignment
is the paper decision reader. Screen committed heads before hydrating full
evidence, then isolate expensive reads by game occurrence while preserving
campaign ordering, ledger evidence, and occupied slots. Validate against the
13-game, 1,592-snapshot read profile and measure durable decisions from the
scheduled target. The audit's small fixture checked shortlist parity alongside
the existing writer. Production-sized performance and fault isolation remain
to be proven. Backup and capture runway and ordinary odds publication have
separate implementation assignments.

### Paper decision reader implementation

Implemented on local `main` at `1034ed4de0594b19a80a5d07e75581f5e977ce53`
from baseline `879f3c2a1566cd75c25ee24ca1a46fcf0f5984f5`.

The normal paper decision worker now screens each due occurrence's committed
heads and hydrates the exact reference, book and contract for qualifying offers.
It keeps the usable count and the price witness needed by the ledger. The
dispatcher checks storage runway for the wave and again before each write.
It runs up to six occurrence transactions concurrently. The dispatcher lock
coordinates worker instances and the event lock precedes the repeatable-read
snapshot. Ordered campaigns on the same occurrence share the slot calculation.
The decision and its trail commit together. A statement timeout rolls back the
occurrence's evidence-read savepoint, then records the failure. Serialization
retries obtain a fresh snapshot and recheck the scheduled read window.

The matched disposable PostgreSQL 16.15 replay restored the same 13-game,
1,592-head fixture for each arm and scheduled three concurrent 64-book native
publication transactions. The baseline hydrated 1,592 snapshots and took
870 ms to read. The candidate hydrated 50 snapshots, including 38 sizing
candidates. Its slowest occurrence read took 124 ms. Summed sizing time was
48 ms before and 56 ms after, with 76 sizing calls in each arm. An independent
connection saw all 26 decisions and trails by T−10 plus 1.543 seconds before
and 0.829 seconds after. All 26 outcomes, frozen payloads and normalized
trail fields matched. A four-second statement timeout left the other 24
decisions visible by plus 0.740 seconds. The affected occurrence's two
campaigns recorded `dashboard_evidence_read_timeout` by plus 4.680 seconds.
The competing dispatcher and restarted worker each wrote zero decisions.
The retained live timeout used JIT. The local replay used authored provider
payloads and a PostgreSQL build without JIT. See
`.local/t10-reader-replay-20261207/replay-method.md` and
`.local/t10-reader-replay-20261207/matched-final-2/`.

Both managed local web instances restarted and returned HTTP 200 for
Experiments and the T−10 trail. The local database has schema 143 and no paper
campaigns. The disposable PostgreSQL run passed 68 tests and three subtests,
including the Experiments and T−10 trail screens in Chromium and a decision
retry that picked up a newly committed ordinary book revision. See
`.local/t10-reader-closeout.TxP2UKoc/junit.xml` and
`.local/t10-reader-replay-20261207/local-integration.json`. The managed local
data startup was refused with `Collection
ownership moved to the server`. The existing ownership guard remains in place.
The kickoff hosted read showed web at `879f3c2a`, collector and archive at
`c5e1ce01`, and schema 143. The candidate is local. Next owner is the Predict
release owner for an authorized deployment, then the lead engineer to observe
the first naturally due busy window and measure durable commit on the new
collector.

### Backup and protected capture runway

The next implementation assignment runs alongside the paper reader release.
At 10:22 PM Eastern on December 7, the off-host job still reported insufficient
disk headroom for both daily and migration backups. The spool filesystem had
1,615,593,472 bytes free, and the latest verified backup receipt was December
5 at 2:35 PM Eastern. The audit's daily preflight estimate was 9.26 GiB free.
Recompute the requirement from the live source sizes and actual spool mount.

Restore a verified off-host recovery point and rehearse its isolated restore.
Then demonstrate admission and persistence for the next protected capture
window with measured research, SQL, and disk headroom. Use the current
schedule and existing reservation rules to size the work. The forecast is
read-only, so verify the reservation and actual claim separately. Coordinate
with the release owner before any shared host or deployment change. Leave
historical evidence and the ordinary odds publication path intact.

The December 7 capture release `ef9e103d` passed [hosted CI](https://github.com/dock108dev/predict/actions/runs/47981774312).
Web, collector and archive all report that revision and are healthy on schema
143. The 4 MiB research allowance increase addresses the measured 3,895,701-byte
shortfall for the next eligible window. Optional writers charge the incremental
top-ups for that window and its overlaps under the shared writer lock. The
collector converts the top-up into the existing per-game hold at claim.
Already-paid publication continues to use the same locked transaction and
settlement path.

The next scheduled opportunity measured at 10:56 PM Eastern is December 8,
5:50–5:51 PM Eastern, with one NCAAB capture and no overlapping window. Its
5,242,880-byte top-up fits within 5,519,167 bytes of shared research headroom.
PostgreSQL has 626,230,249 bytes past the existing write runway for that window.
The host has 441,679,872 bytes past its disk floor and the capture's projected
append. The saved hold is zero before claim. The first naturally due capture
still needs its durable checkpoint, market evidence, original receipt and
settled accounting witness. Focused disposable PostgreSQL coverage includes
an optional-save refusal before claim, overlapping windows, reconnect,
settlement, cancellation and expiry. The two managed local app instances
returned HTTP 200 for Experiments and the T−10 trail.

The backup spool is on the 40 GB root device. The initial free-space sample was
1,525,805,056 bytes, versus 9,958,537,239 bytes required for the fresh daily and
8,056,215,826 bytes for the pending migration. The 6 GB preflight floor is
included in both requirements. At 10:53 PM Eastern the backups directory was
20,298,870,784 allocated bytes, including 15,858,876,416 bytes in eight raw migration
dumps. The ordinary odds archive retained 963,796,992 allocated bytes for the
last seven complete UTC days. PostgreSQL, the hosted collection state and the
local archive have separate limits or retention behavior.

Keep the 40 GB host for the current workload with bounded local retention.
Daily staging is reused and needs roughly 10–11 GB free under current database
limits. Full migration dumps accumulate per schema release, and the local
odds archive is currently append-only. Its latest seven-day sample implies
roughly 4 GB per month at the same pace. A 100 GB disk would add roughly
14 months of odds history at that rate before accounting for new migration
dumps or changes in collection volume. Any future local-retention change
should preserve qualified rollback sources and keep older exact evidence
available from verified off-host storage.

Two redundant historical host files held 1,455,640,576 allocated bytes.
Their private Mac archive copies matched SHA-256, and the complete PostgreSQL
archive decode and SQLite quick check passed before reclaim. Existing rollback
sources and the latest pending migration remain subject to qualification and
retention. The root spool measured 2,986,360,832 free bytes after this reclaim.

At baseline, the latest verified backup of either kind was a migration copy
on December 5 at 2:35 PM Eastern. The prior verified daily was December 4
at 7:46 PM Eastern (December 5 UTC).
A retained December 3 R2 ciphertext decrypted and fully restored into a
disposable PostgreSQL 16 cluster, matching 134 migrations and recovering 12
saved campaigns and 431 saved runs with no collector started. That rehearsal
precedes schema 143 and does not qualify the fresh recovery or T−10 trail.
The source and rehearsal witnesses, R2 inventory, local HTTP checks and
capacity samples are in `.local/predict-runway-20261207.Jjl4UzTj/`.
Provider ledgers, held or interrupted charges, depth staging and original
response files and manifests are separate recovery dependencies under the
collector's state mount. PostgreSQL restores need those stores reconciled
before dispatch.

The normal job completed both uploads on December 7. The pending
pre-migration dump was verified at 11:21:17 PM Eastern. The daily snapshot
was taken at 11:22:21 PM and verified at 11:28:42 PM Eastern. The independently
retrieved daily was 2,016,020,906 bytes and matched the R2 sidecar and upload
receipt. There were no deferred items and the normal rotation retained three
verified points. The 11:37 PM timer run also completed without deferrals.
Four older migration dumps were moved to the Mac after SHA-256 comparison
with the qualified source and a complete PostgreSQL archive decode.
The newest migration source and three older, unuploaded sources remain on
the host. No volume was purchased.

At the 11:42 PM Eastern closeout, the root and spool filesystem had
10,639,347,712 free bytes. The projected daily preflight was 9,997,932,567
bytes. That leaves about 641 MB for growth at this footprint. A new full
migration dump can consume more than this margin, so the local retention
decision matters before the next schema maintenance. PostgreSQL had
3,930,823,703 allocated bytes, 3,656,735,767 outside the active odds board.
The research pool had 5,501,526 bytes of unreserved headroom. The December 8
5:50 PM Eastern window remains
covered by the existing admission boundary for 5,242,880 bytes. A separate
6:20 PM window showed 15,728,640 bytes of forecast top-ups.

The documented OpenSSL command failed on the fresh object while buffering
the CMS input. Recovery helper `42c0975b` streams the uploader's AES-GCM
envelope and publishes plaintext only after tag verification. Its [CI](https://github.com/dock108dev/predict/actions/runs/47988208928)
and [CodeQL](https://github.com/dock108dev/predict/actions/runs/47988208838) checks passed. The replacement
passed the retained older ciphertext and the exact fresh object. Restoring the
fresh object into a separate UTF-8 PostgreSQL 16 cluster matched all 143
migration digests and the source witnesses for a saved campaign, frozen
replay, recorded first decision and trail, and saved market pull. The matching
read-only app reopened all six selected views. The dump preserved the saved
Stop and pause state and 1,450 staged SQL rows. The rehearsal started no
collector. See `fresh-restore-proof.json`, `backup-after.json`,
`backup-timer-after.json`, and `storage-closeout.json` in the evidence directory.

### December 8 migration backup retention

Keep the 40 GB host. At kickoff the spool had 10,543,472,640 bytes free
against a 10,023,114,775-byte daily preflight. Four pre-migration dumps were
still on the host. The uploader would repeatedly select the newest qualified
source, see that it already had a receipt, and leave older sources untouched.

Release `0ca32b5f` keeps the two newest usable migration dumps on the host.
Under the release lock, it removes older sources only after off-host
verification of the ciphertext and sidecar and a local identity recheck.
Older unverified or previously retired sources can be uploaded through the
ordinary job. The three-point R2 rotation keeps the newest verified daily
while the migration backlog drains. The focused local run passed 99 checks,
including daily admission after reclaim, interrupted upload, same-length
remote corruption, and replacement of a local archive during remote
readback. No schema change or provider control change is required.

The [hosted release](https://github.com/dock108dev/predict/actions/runs/47994328757)
and [CodeQL](https://github.com/dock108dev/predict/actions/runs/47994327938)
passed. The release-triggered uploader verified and reclaimed the first
older dump. A second invocation of the same systemd service verified and
reclaimed the last. Neither run deferred a backup. The host kept its two
newest rollback dumps, and the current daily plus both older dumps were
present in R2 with matching checksum sidecars. The host ended with
14,792,671,232 bytes free against a 10,025,080,855-byte daily requirement.
The enabled timer now runs this policy without manual file moves. No live
schema migration was needed for qualification. Evidence is in
`.local/predict-migration-retention-20261208.hyTc68ad/`.

### Protected capture closeout

December 8 pre-release measurements used collector and archive
`ef9e103d231a8736230b8d39950263abeada7f8f`, web
`0ca32b5f69987a698bb7d15dcce023102218da38`, and schema 143. At 12:55 AM
Eastern shared research had 5,423,202 unreserved bytes. Existing late holds
were zero. The 6:50 PM window grew from 12 to 16 occurrences while discovery
ran normally. Twenty-six current-schedule captures across seven windows
needed 106 MiB of incremental reservations. The retained source-frame read
found the same 26 occurrences. The exact game, schedule, and policy IDs are
in `schedule-refreshed.json` in the evidence directory.

| December 8, Eastern | Captures | Top-up | Maximum top-ups through the window |
| --- | ---: | ---: | ---: |
| 5:50 PM | 1 | 5 MiB | 5 MiB |
| 6:20 PM | 3 | 15 MiB | 20 MiB |
| 6:50 PM | 16 | 68 MiB | 88 MiB |
| 7:20 PM | 1 | 2 MiB | 90 MiB |
| 7:50 PM | 3 | 6 MiB | 96 MiB |
| 9:20 PM | 1 | 8 MiB | 104 MiB |
| 9:50 PM | 1 | 2 MiB | 106 MiB |

The first two windows can retain up to 20 MiB of additional evidence on
this sizing model. Their unused claimed holds return on settlement.
Cancellation and expiry release forecast demand and any remaining hold.
The sizing charges all earlier windows the full estimate and credits no
future releases. The refreshed shortfall including metadata runway was
105,987,998 bytes. There were no old late holds available to settle, and
retained evidence stays available. The allowance rises by 116 MiB, from
2,340 to 2,456 MiB, including about 15 MiB of initial headroom for schedule
changes and ongoing writes. The storage gates continue to apply to each
actual write.

The locked admission path now protects eligible top-ups across the next
24 hours. It also keeps 256 KiB for PostgreSQL task metadata growth while
captures are pending or claimed. In the replay at a cap equal to the holds,
the last manifest could be refused after claim updates allocated more SQL
pages. With the extra room protected, the 16-member replay rejected an
optional save before claim, dispatched one exact-ID request, saved 16
checkpoints and market receipts, and settled 16 objects with zero held.
Each member retained a stable checkpoint ID, one attempt and zero remaining
storage hold. The separate overlap replay covered cancellation, expiry and
opening a new connection after claim. Existing Stop, Pause, rate, account,
SQL, disk, and ordinary intake tests ran in the focused checks. Local
PostgreSQL passed 76 tests. The portable run passed 65 tests and 16 subtests.
Both managed app instances returned HTTP 200 for Experiments and the T−10
trail after restart. Hosted data ownership remains with the collector.

The [guarded release](https://github.com/dock108dev/predict/actions/runs/47998327061)
installed `040ea854fd0a877a9695d022bdb40b4ec2645abf`.
[CodeQL](https://github.com/dock108dev/predict/actions/runs/47998326641)
passed. At 1:01 AM Eastern
web, collector, and archive all reported the exact revision and healthy
status on schema 143. Shared research had 127,055,007 bytes unreserved.
After the three busy windows the model leaves 34,518,175 bytes. After all
seven windows and the metadata provision it leaves 15,643,807 bytes.
The runtime reported dispatch enabled, no global Stop or source pauses,
8,054 available provider objects, zero held, and the existing 193
interrupted objects. There is no hosted 16-member service-time sample yet.
The protected original-response lane has 44 of 4,096 entries and
1,389,455 of 268,435,456 bytes in use. Its worst-case page check needs
16,842,752 bytes. The next normal ordinary Monitor slot was 1:20 AM Eastern.

| Meter on the 40 GB host | Before the release | Installed |
| --- | ---: | ---: |
| Shared research unreserved | 5,423,202 B | 127,055,007 B |
| PostgreSQL durable allocation | 3,712,441,367 B | 3,701,251,095 B of 4,294,967,296 B |
| PostgreSQL active board allocation | 274,472,960 B | 274,513,920 B of 536,870,912 B |
| Host free space seen by app | 14,619,275,264 B | 14,529,380,352 B |
| Backup spool free space | 14,619,856,896 B | 14,529,396,736 B |
| Daily backup preflight | 10,053,507,095 B | 10,042,873,879 B |
| Margin over daily preflight | 4,566,349,801 B | 4,486,522,857 B |

Charging the full slate at the existing three-times write estimate leaves
251,093,993 bytes below the durable SQL cap and 13,121,404,928 bytes above
the app disk floor. Charging the same projected growth both against free
space and into the next daily backup estimate leaves 3,818,055,657 bytes
of backup margin. The two qualified on-host rollback copies match the
baseline identities and the verified off-host daily is still present.
The daily backup requirement remains covered. Exact keyed reads matched
all 143 migration digests and the restored witnesses for the saved campaign,
frozen replay, pinned checkpoint, decision and trail, and market pull.
Saved collection controls matched the baseline.

The local odds archive added 963,796,992 allocated bytes over December 1–7
UTC, or 137.7 MB per day. At that rate alone, the measured backup margin
runs out around January 9, 2027 Eastern. Using the full projected capture
growth moves that trigger to around January 4. Track the spool margin
against that earlier date for the retention follow-up. Additional
PostgreSQL or migration-dump growth would advance it.

Evidence is in `.local/predict-capture-closeout-20261208.AFY9p9MW/`.
Use `closeout-meters.json` for the window-by-window balance,
`schedule-installed.json` for exact occurrences, and
`sql-verified/junit.xml` for the disposable replay results.

#### Prompt 2 live capture

The first pending capture is December 8, 5:50–5:51 PM Eastern, for SGO event
`O3xXsMbhwKcRYUHrrOpk`, schedule
`19a2d34c3ec127c546dc3bb3ca5d957e8856e29a3fdb51ce5d78987f09aec280`.
Refresh the schedule before claim. After 5:51 PM, use the read-only audit
to confirm the claim, checkpoint and market evidence, original receipt
digest, zero remaining game hold, and resolved provider ledger and charge
breakdown for that exact attempt. The script reproduced one historical
settled capture from December 7 while qualifying zero December 8 captures
before their target.

```sh
evidence=$(cat .local/predict-capture-closeout-active)
ssh -o BatchMode=yes hetzner 'docker exec -i predict-collector-1 python -' \
  < "$evidence/measure-installed.py" > "$evidence/storage-evening.json"
ssh -o BatchMode=yes hetzner 'sudo python3 -' \
  < "$evidence/host-snapshot.py" > "$evidence/host-evening.json"
# Read the completed occurrence after 5:51 PM Eastern.
ssh -o BatchMode=yes hetzner 'docker exec -i predict-collector-1 python - 2026-12-08T17:50:00-05:00' \
  < "$evidence/capture-audit.py" > "$evidence/capture-live-1750.json"
```

#### Prompt 1 busy window

The separate paper check is for the 6:50 PM Eastern busy window and
6:50:10 PM durable decision deadline. The refreshed preflight found 16
expected occurrences in one active campaign. Begin the independent read
at 6:49:30 PM. It samples committed decisions and trails on either side of
the deadline and takes a final reading after 6:51:35 PM. Count trades,
legitimate passes, evidence failures, and deadline misses separately from
the storage-capture outcomes. PostgreSQL commit timestamps are disabled, so
a later read of an early `decided_at` cannot establish on-time commit.

```sh
evidence=$(cat .local/predict-capture-closeout-active)
ssh -o BatchMode=yes hetzner 'docker exec -i predict-web-1 python - 2026-12-08T18:50:00-05:00 --observe' \
  < "$evidence/prompt1-audit.py" > "$evidence/prompt1-live-1850.json"
```

The closeout chat has follow-ups at 5:47 and 6:47 PM Eastern on December 8.
The normal backup timer continues to supply daily backup evidence.
The next naturally required schema release remains the live observation
for migration-dump retention.

### Ordinary odds publication latency

Prompt 3 targets about one second from ordinary receipt to committed board
availability. Start from installed capture release `040ea854` and confirm the
actual code and runtime under test. Keep the December 8 scheduled checks for
the paper reader and protected research capture tied to their installed
revision.

The December 7 Nets–Bulls refresh took 13.555 seconds from receipt to observed
commit. Page preparation, reference upsert and linking, and current-row writes
were the largest measured pre-commit stages. A separate 9.671-second
post-commit calculation held the ingress call after the quote was readable.
The authored shape-matched baseline committed in 0.909 seconds locally.
Establish a representative baseline for the hosted slowdown before selecting
a change. Measure exact native venue delivery through commit alongside the
sportsbook path, and compare current-receipt latency and delay to the next
receipt separately.

Use `.local/t10-evening-20261207.P0ZVlg/hourly-trace/report.md` and the
`nets-shape.json`, `test_nets_shape.py`, and `exact-offer-witnesses.json` files
in `.local/predict-lead-audit-20261207.6aYxRf/`. Verify identical committed
offer facts across Dashboard, Follow, and Data with ordinary concurrent
collection, and preserve receipt ordering, finite confirmations, capture
reservations, and paper decision evidence.

The three hosted roles began on `040ea854`, healthy on schema 143.
The local code baseline was `91975892`, which changed only this tracker
relative to the installed version. The replay added occupied reference,
history, line-presence, offer and snapshot relations and a competing native
writer. The authored changed page committed in 1.108 seconds before changes.
Reference admission and linking took 415 ms versus 159 ms on the sparse
initial page. This recreated the extra reference work and the 296/57/239
affected/published/expired split. The hosted-scale latency itself is still
unexplained by this fixture.

The final scaled replay committed the reprice in 0.994 seconds and three
later confirmations in 0.700–0.712 seconds. Preparation fell from 179 to
84 ms and reference admission plus link resolution from 415 to 388 ms.
The final replay wrote about 40.0 MB of WAL through the changed page plus
its competing native turn, close to the baseline. A separate 24-image
native replay used one prior-head query instead of 24 and reduced median
writer time from 67 to 62 ms. Exact-ID sportsbook refreshes hand off
post-commit calculation to the durable pregame work owner. This frees the
awaited ingress turn while keeping each offered price and its dependent
board update in the original transaction. Tagged cohort staging keeps its
own receipt and recovery path.

Retain release and exact live evidence under
`.local/ordinary-odds-publication-20261208/`. Keep the 5:50 PM capture
and 6:50 PM paper checks on December 8. For each observation, record the web,
collector, archive and schema identities before and after that check.
Classify any mixed-revision sample by the exact role that produced it.
Do not compare a pre-release receipt against candidate timings.

The [guarded release](https://github.com/dock108dev/predict/actions/runs/48069846393)
installed `3ef5d10d53f90748e62ed9fa66a292f2e32b2252` on all three healthy
roles on schema 143. The candidate passed 480 portable, 132 PostgreSQL and
64 Chromium checks. CodeQL passed. Dispatch resumed with no global Stop
or source pause.

At 8:30 and 8:33 AM Eastern, ordinary sportsbook pages committed in 3.263
and 3.584 seconds. All 20 and 2 affected venue heads had expired terms or
depth. At 8:36 the first observed page with eligible dependent heads
committed in 2.722 seconds. It published two exact Anaheim–Ottawa Novig
offers, with 52 others expired. Dashboard returned both revisions at
2.953 seconds from receipt and rendered the rows below the viewport at
about 3.75 seconds. A first in-viewport sportsbook frame was not observed.
Signed-in Data later opened the exact +170 Novig snapshot and showed the
same +171 fair odds and its saved DraftKings +160 input.
The 8:36 page spent 1.094 seconds writing current rows, 371 ms admitting
and linking references, 343 ms on the board and 3 ms in the commit call.
The 8:33 page had no board writes and spent 1.973 seconds admitting
references. Post-commit exact-refresh calculation no longer held ingress
on the three installed receipts.

A Boston–Florida Novig depth refresh committed in 0.403 seconds. The
same dashboard revision read at 0.775 and painted in view at about 1.45
seconds. A simultaneous Polymarket US Boston–Atlanta depth change took
6.059 seconds to commit, including 2.612 seconds waiting for sportsbook
priority and 1.956 seconds on the publication lock. Data read it at 6.688
and painted at about 7.88 seconds. The approximately one-second target
was met by the scaled local sportsbook reprice and the fast native
witness. All three sampled installed sportsbook commits missed it.

The collection lead owns the remaining live latency work. Profile the
reference and current-row SQL statements on the next naturally busy
receipt, and preserve the exact native receipt-to-writer queue timings.
The next normally paced working refresh was expected around 8:39 AM
Eastern. Keep the evening paper and capture observations on their
scheduled windows and record the installed role revisions there.

### December 8 Dashboard readiness

The owner asked for the three assignments to finish as one release closeout
and for the signed-in hosted Dashboard to be ready for tonight's games by
**5:00 PM Eastern on December 8, 2026**. Start from installed
`3ef5d10d53f90748e62ed9fa66a292f2e32b2252` and retain that verified rollback
point. Continue the focused sportsbook SQL and native writer contention work
through the normal guarded release. Verify tonight's actual slate, exact
offer agreement, source freshness, and clear incomplete-data states on the
installed app. Recheck capture, provider, SQL, and backup capacity before
handoff. Report the roughly one-second target separately from Dashboard
readiness, with exact live timing evidence and any remaining gap.

The 5:50 PM scheduled capture and 6:50 PM paper decision window are
live observations after the Dashboard deadline. Keep their existing
observers and record the exact installed revision and result at each.

#### December 8 morning rollout and evening check

At 10:04 AM Eastern, [guarded CI 48084905242, attempt 2](https://github.com/dock108dev/predict/actions/runs/48084905242/attempts/2)
installed `23ee8fbabc2c535bc14a8454956be2ab5d402b39` on web, collector,
and archive. All three roles were healthy on schema 143 after deployment.
The guard passed 1,219 portable, 257 PostgreSQL, and 87 Chromium cases.
The starting same-schema rollback image set and guarded configuration are
verified off host in `.local/dec08-dashboard-closeout/capacity/rollback-3ef5d10d/`.
The normal current and previous image retention policy remains in effect.

The signed-in Dashboard rendered all 61 acquired games in its normal filters
(49 NCAAB, 10 NHL, and two NBA). All kickoff times agreed with the public
schedule and all 26 protected times were unchanged from the earlier forecast.
Seven additional public NCAAB games were absent from the SportsGameOdds slate.
The first pricing gaps were expired or unavailable current native prices for
53 games, upstream sportsbook quote omissions for six, and an unresolved exact
native link for Mississippi Valley State–UConn. One game had a qualifying
offer at the 10:06 AM read. Dashboard, Follow, and Data matched on the
Celtics–Hawks Polymarket US Under 217.5 revision `b489abdf` at +100, BetMGM
−110 reference, −101 fair, +0.44% EV, and $5,032 at the posted ask. The browser
checks sent zero provider requests, and the collector kept dispatching under
the existing controls. All-sports Ranked returned 200 in 9.699 s of handler
time. NBA + Polymarket took 0.539 s. The per-game schedule, reasons, screenshots,
and exact read evidence are in `.local/dec08-dashboard-closeout/slate/installed-23ee8fba/`.

The matching native receipt for revision `b489abdf` took 6.616 s to commit
and 7.084 s to the first matching Dashboard response. It spent 3.804 s before
writer submission and 1.786 s acquiring the publication lock. The 10:10 AM
ordinary sportsbook receipt applied four Colorado–St. Louis Kalshi revisions.
It committed in 3.227 s, with 0.813 s of publication-lock wait and 0.609 s of
current-row writes. The first exact Follow read took 3.533 s and Data took
3.767 s. The general Dashboard list read the same revision after 14.323 s,
when execution had expired, and preserved the posted price with the reason.
The roughly one-second target remains open. The timing joins and overlap
replay are in `.local/dec08-dashboard-closeout/publication/`.

The 10:04 AM capacity check projected 12.3 MB of shared research headroom,
123.4 MB of PostgreSQL headroom, and 2.37 GiB of backup spool margin after the
full scheduled capture load. Web and collector both applied the 4.5 GiB
database guard on the existing 40 GB host. SportsGameOdds showed 7,316
available objects above the account reserve, zero active holds, and 49 of 50
available request slots. The preflight saw one pending 5:50 PM capture and a
24-decision cohort across 24 planned captures at 6:50 PM. Exact receipts and
projections are in `.local/dec08-dashboard-closeout/capacity/installed-final-1004/`.

The 4:30 PM same-chat check refreshes the hosted roles, slate, source progress,
and capacity for the 5:00 PM decision. Independent server observations start
at 5:49:30 PM and 6:49:30 PM and record the roles they actually run against.
Same-chat follow-ups at 5:53 PM and 6:53 PM retrieve their saved capture and
durable paper evidence separately. The custody paths and commands are in
`.local/dec08-dashboard-closeout/readiness.md`. The morning check establishes
readiness to observe. Evening outcomes are pending their natural windows.

#### December 8 executable price follow-up

The 10:06 AM slate check found expired native confirmations in all 53
acquired games with saved prices and no current execution. Bucknell–UMBC
had available sportsbook inputs and exact references. Two native catalog
heads received before expiry first reached admission about 20–21 seconds
later. Other first-stage gaps were six upstream sportsbook omissions and
one unresolved native link.

Release `19c31f75` publishes completed venue catalogs without waiting on
slower venues, and publishes ready Polymarket stream images while unrelated
HTTP fallback reads are in flight. Release `cb5dd60e` brings one still-usable
priced market per Novig event forward in a catalog's write order. The
[guarded release](https://github.com/dock108dev/predict/actions/runs/48096218925)
and CodeQL passed, and all three roles were healthy after deployment.

The signed-in walkthrough on `cb5dd60e` rendered all 61 acquired games,
matched an exact Celtics–Hawks offer across Dashboard, Follow, and Data,
and made zero provider requests. The 10:54 AM follow-up observed nine games
with current execution, 45 with saved prices and no current execution,
and the same seven source or link gaps. A live multi-event Novig receipt
admitted the first priced head before expiry in three of six games.
Several other catalog batches still reached the writer after expiry.
Provider pacing and evidence validity are unchanged. The near-slate refresh
and the existing capture and paper observers remain scheduled. See
`.local/executable-slate-20261208.MvjYQsKL/report.md` and its per-game files.

#### December 8 full-slate expiry trace

The 11:18 AM Eastern read found 52 games with saved odds and no current
execution, two with a current price and EV, six without a source sportsbook
quote, and one without a verified native link. A 19-game Novig catalog
response arrived in 247 ms with 8.982 s of evidence left. Only five games
had a priced head reach the publication marker in time. In a separate
six-game Kalshi order book response, all terms had expired before receipt.
An unchanged Novig ask could also be ignored when a richer direct book
was still stored after expiry. Release `bdbd6fc2` restored witnessed size
for 32 same-price offers across four games by 11:33 AM Eastern. The
11:32:30 read still showed 50 games with saved prices and no current
execution. Installed release `8588d9f8` submits ready venue catalogs in independent
bounded batches and records when each catalog was ready for its writer.
The overlap regression passed for a 19-game fixture. At 11:39 AM a live Novig
catalog reached the writer 8 ms after it was ready and its first 24-row batch
committed 3.345 s after the named receipt. Later batches still missed their
deadlines after other writes. The 11:40 AM slate had three games with current
execution, 51 with saved prices only, and seven source or link gaps.
Keep the broader live publication and terms-before-book work open.

The receipt, aggregate clock, per-game gap, and exact commit records are
in `.local/slate-coverage-20261208.CZZLOCrs/report.md`. Guarded CI is
[run 48104118072](https://github.com/dock108dev/predict/actions/runs/48104118072)
for replacement size and
[run 48107199781](https://github.com/dock108dev/predict/actions/runs/48107199781)
for independent write batches.

#### December 8 recorded odds and slow pulls

Upcoming displays observed asks, size and recorded EV after the former
quote freshness deadline. Time alone does not trigger another quote read.
Expiring evidence can still be inspected in Data, and insufficient T−10
decisions now retain observed quantity and recorded fair odds when supplied
by the exact snapshot. Exposure and executable paper fills follow their
existing validation.

Ordinary SportsGameOdds HTTP uses the existing turn deadline. A completed
page finishes evidence and accounting, and an interrupted paid request keeps
its unresolved charge. A timed-out native turn releases its unowned pulls,
while a shared request with another reader can finish. Local SQL, browser
and transport evidence is in `.local/observed-odds-20261208/`.

At 12:34 PM Eastern the [guarded release](https://github.com/dock108dev/predict/actions/runs/48118638688)
and [CodeQL](https://github.com/dock108dev/predict/actions/runs/48118638424)
passed, and `78243cfe` was healthy on all three roles. The signed-in read
covered all 61 acquired games and rendered 193 distinct recorded revisions
with EV and observed size after their execution deadline. Bucknell +163
still showed $2,152.19 observed and +0.44% recorded EV at 12:34:57 PM.
The database snapshot found 54 games with posted prices and two with
currently executable native prices. Browser reads sent zero provider
requests. See `.local/observed-odds-20261208/report.md` for the evidence.

#### December 8 receipt-driven odds and calculation order

Dashboard, Ranked EV, Follow and Data use the latest committed observation
and calculate from available exact inputs. Quote and HTTP cache age remain
in evidence. The board removes games on kickoff or source cancellation or
postponement. A newer sportsbook reference recalculates the stored venue
price without rewriting its receipt. Paper experiments retain their own
fill qualification and frozen evidence.

The native writer finishes the selected calculation. An exact offer's
waiting revision can be replaced by a newer received revision. Ordinary
SportsGameOdds uses one paid request at a time and the existing 15-minute
per-game refresh cadence. Monitor commits the current board and stages
its retained projection before releasing the pull. The local calculation
owner finishes the staged projection with the existing recovery path.

The 1:00 PM Eastern pre-release trace captured 24 SportsGameOdds page turns
with zero overlap. Median HTTP was 0.233 seconds. Median ingress wait and
work was 5.030 seconds across 23 admitted pages. For 15 Monitor cohort
samples, the post-commit cohort projection took a median 2.489 seconds.
The queue replay committed A, omitted superseded B, retained an unrelated
offer in B's batch and committed C. Evidence is in
`.local/receipt-driven-board/`.

At 1:20 PM Eastern all three roles were healthy on `2ad6c7bd`. The
[guarded release](https://github.com/dock108dev/predict/actions/runs/48127362821/attempts/2)
and [CodeQL](https://github.com/dock108dev/predict/actions/runs/48127362168)
passed. The signed-in Dashboard covered 61 acquired games and showed
prices for 54. Fourteen browser reads issued zero provider requests.
Hofstra–Columbia recalculated when a new sportsbook receipt arrived
against the same recorded Novig +190. The board showed +192 fair odds,
−0.72% EV and $375.44 observed. The observed SGO page published 58
revisions and committed about 6.07 seconds after receipt. At 1:22 PM
there were zero pending SGO game calculations. The separate retained
Monitor recovery was verified with disposable PostgreSQL.

## December 7 interface audit

The reusable audit prompt is in `docs/development.md` under **Predict
interface audit prompt**. The run started from local `main` at `c5e1ce01`
with the Dashboard copy and diagnostics changes already in the working tree.
The walkthrough covered Dashboard, Data including Market history and Game
scores, Experiments including creation and audit, Settings, and the T−10
trail. The app showed that selecting Dark only affected Settings. An
Experiment audit read failure had no retry. Settings retained the last
collection facts after a failed refresh without dating them. Default Data
filters placed odds bounds above every result, and a filtered empty result
described missing prices as missing games.

The local changes use the shared theme and navigation across those screens,
put odds bounds under More filters, and distinguish filtered-out prices
from the game schedule. Experiment audit and T−10 trail now offer a retry.
Settings dates the retained status and disables collection controls after a
failed read. The workspace guide now describes the current paper-trade
ledger and first-decision audit.

Both managed local ports returned HTTP 200 for the T−10 trail after applying
existing migration 143. The pre-migration custom dump is 464,978,240 bytes
and its table of contents was verified in
`.local/predict-ui-audit-schema-143.l8sfrV/`. Chromium exercised eight local
routes at 390 and 1280 px, including display preferences, Data filters, and
trail retry. The local store had no upcoming offers or paper campaigns.
Disposable PostgreSQL and browser cases covered populated Dashboard and
Follow, saved Data evidence, completed paper decisions, and acknowledged
collection controls. All 35 selected browser cases and 11 asset tests
passed. This is local working-tree evidence.

## Predict current market publication and live paper

The December 6 assignment shares one committed current-market read across
Dashboard, Follow, Data Upcoming and game detail, and the T−10 paper worker.
Local `main` and the three healthy hosted roles started at
`fe16bd4b89c0f1e1040a1366d74315286e2295a3`. The installed database was on
migration 142. The hosted collector was running with dispatch enabled and no
global Stop or source pauses at the kickoff read.

The active Win $25 · Official Liquidity · Dec 5 campaign runs through
December 31. Its live terms specify a 4% minimum EV before fees, -300 to +300,
size at the ask to win $25, main-line preference, and one side and one total
slot per game. The first naturally due December 6 batch at kickoff was 11:50
AM Eastern, with Vermont at Florida, Maryland at Ohio State, and Tennessee
Martin at South Carolina. The next scheduled batch was 12:50 PM Eastern.

On the baseline, Dashboard and Follow showed the same Polymarket US Florida
−32.5 full-game offer against Vermont on revision `9134737c` at 8:51 AM
Eastern. The ask was 49¢ (+104), fair odds were +100, and before-fee EV was
2.04% at the default $25 basis, with $490 executable. The exact BetMGM
spread pair was −110 on each side. The venue receipt arrived at 8:50:56 AM
and PostgreSQL published it at 8:50:59 AM. The default first Dashboard packet
had the previous prepared revision `856a8609`, with the same priced values.
During the same read window, the Data list showed a Novig +104 reference
for Florida and Hard Rock +100 for Vermont. The drilldown had no native
main offer in this spread. A second witness had Data showing Novig
Tennessee Martin at +900 and 1.14% EV from capture `95c873fe` while
Dashboard and Follow agreed on +953 and expired execution for native
revision `c3fbc8d1`. The browser and PostgreSQL evidence is retained in
`.local/current-market-source-20261206/`.

Disposable acceptance compares one exact offer across two committed revisions,
with one qualifying T−10 decision on the first revision. It also exercises the
independent capture and publication failure cases. Hosted acceptance looks
for the first eligible naturally changing book through the read paths and
the first completed naturally due T−10 batch on the installed revision. The
assigned criteria use real changes and the observed decisions as the stopping
conditions.

## Predict price flow and collector recovery

Active December 5 assignment on the existing `main` checkout. Data owns fresh
polling turns, budget admission and captures. Quant owns exact receipt-to-offer
publication. App and QA own the prepared read contract and browser checks. The
lead owns collector recovery, integration, the guarded release and hosted evidence.

The 1:52 PM Eastern recheck found `7e79b0d5b99924d083b6ec35f73e064167525a13`
and migration 136. Web and archive were healthy. The original collector was
unhealthy with zero restarts. It entered storage shutdown at 11:23:20 AM and
last wrote its heartbeat at 11:23:23 AM. The last SGO receipt was 11:23:11 AM.
The database measured 4,141,194,263 of 4,294,967,296 allowed bytes. SGO reported
82,913 of 100,000 objects used, with 82,914 charged locally, 155 interrupted,
10,000 reserved and zero held. The provider did not report a reset timestamp.
The owner expects the monthly meter to reset on the 12th. The planning date and
the authenticated account evidence serve different purposes.
At 2:06 PM Eastern the authenticated usage endpoint reported 82,914 of 100,000
objects, matching settled local usage, and still gave no reset timestamp.
The initial 80,000-object plan would pause ordinary working turns. At 2:14 PM
the owner selected a 5,000-object buffer. On this 100,000-object plan the
working ceiling is 95,000, leaving 11,931 objects after the existing 155
interrupted objects. Allocate that balance over the remaining operating days.
The live ledger showed 184 objects since midnight Eastern and 3,680 over the
trailing 24 hours. The 15-minute and operating-day acquisition guards,
protected reservations and physical storage checks still apply.

The hosted Python task tree captured `DataRuntime.close` waiting for
`ExperimentDepth.close`, then for a Polymarket US book task still looping in
the disabled branch. That branch closes the stream while its transport task is
being cancelled. The stream close can absorb its caller's cancellation, leaving
the parent task group waiting indefinitely. The collector still held its session
advisory lock. Raw observations are retained in `.local/price-flow-20261205/`.

The transport now collects cancellation from its child while allowing its own
task to be cancelled. A separate 105-second process deadline covers shutdown,
including the event loop's final executor join. A stuck collector exits with
the ownership locks still held. Docker restarts the hosted process, which
acquires both locks and rereads durable controls before dispatch. The local
standalone launcher still restarts itself after a clean maintenance interval.

The stream regression reproduced the installed hang with the previous close
method and passed with the new method. The disposable PostgreSQL 16 rehearsal
checked an actual bloat rewrite and a deliberately stalled shutdown in a
subprocess. A rival could acquire neither ownership lock before exit. A
replacement reclaimed more than 1 MiB, kept every live fixture row, and
preserved the native pause, held SGO objects, and the same claimed T−10
reservation and immutable records. A second replacement honored an explicit
Stop. The full storage-maintenance module passed 29 cases.

The guarded release installed `a629f1e0da980dab05c0a809f6c904f4fdfced69`
with migration 137 on all three hosted roles. The migration backup was
2,052,145,160 bytes. Startup maintenance reclaimed 114,892,800 database bytes,
from 4,140,366,871 to 4,025,474,071. The replacement owned one advisory lock
and recorded its first ordinary SportsGameOdds receipt at 2:30:36 PM Eastern.
Kalshi, Novig and Polymarket US publications were all advancing at 2:31 PM.
[Guarded release](https://github.com/dock108dev/predict/actions/runs/47559132898)

At 2:36:41 PM Eastern, the running collector entered another storage interval
at 4,161,772,567 bytes. Docker recorded a clean exit at 2:36:50 and restarted
the same container with a new process. The next ordinary SGO receipt was
accepted at 2:37:15. The monitored advisory owner count never exceeded one.
During the separate web-only restart, the collector kept the same runtime
and PID, continued to update its heartbeat, and advanced native publication
from 2:37:46 to 2:38:12. The 80 sampled checkpoint anchors and all nine stable
fingerprints of the pinned 15-record export matched.

The signed-in Dashboard and Follow showed Devils moneyline at Pittsburgh
on Polymarket US at 54¢ and +3.93% on the published $25 basis. The native
confirmation was 2:35:30.801 PM, source receipt 2:35:31.296, snapshot write
2:35:33.210 and browser observation 2:35:38.501 Eastern. Data reopened the
same revision at desktop and 390 px widths. PostgreSQL does not expose the
transaction commit timestamp on this host. The scoped browser trace recorded
11 responses with zero provider requests and zero scheduled calculations.

The hosted planning status exposed one remaining scheduling error. The 24-hour
monitor had 83 retained events, but it used six unscoped discovery costs from
November 18–19 totaling 850 objects. That predicted a 52.5-hour discovery
interval under the 391-object daily allocation. Discovery pacing needs costs
from the selected window and fresh affordable slices when the whole slate
cannot fit. Ordinary exact refreshes and protected capture keep their own
admission checks.

Three supervised handoffs in the first 14 minutes also showed where working
storage was turning over. The 2:44 PM restart compacted about 50 MiB from the
native offer and snapshot relations. Add them to the existing online page
reuse pass so dead pages can be used again without a collector handoff.
Retained snapshot rows and physical and protected storage limits still apply.

The follow-up installed `27569bd785b0f41042f2b74e61fd2c3cc79862c0` on all
three roles with migration 137. The observed discovery forecast was 85
objects and 5.5 hours. The 5,000-object reserve and 95,000-object working
ceiling remained active. Local and hosted tests covered missed turns,
partial league and time slices across restarts, exact commits and retained
history. [Follow-up release](https://github.com/dock108dev/predict/actions/runs/47562012439)

St Mary’s at Oklahoma State was naturally due at 3:05 PM Eastern. SGO
responded at 3:05:01.597. The normalized checkpoint was written at
3:05:04.546 and commit was observed at 3:05:05.365, before 3:06. Data opened
the matching saved pull. The protected archive independently verified its
97,659-byte original response. All nine 2:50 captures on the preceding
revision were also timely. Devils at Pittsburgh used the shared batch
received at 2:50:04.303 and committed at 2:50:13.371. Earlier in the hour,
the same matchup provided the Dashboard and Follow witness.

Both 3:20 captures committed by 3:20:06.026. Discovery recorded that it
yielded to the protected window. A storage handoff began at 3:20:23.483
after both commits. The restarted collector accepted an ordinary SGO
receipt at 3:20:50.748 and native publications advanced by 3:21:03.

Between 3:24 and 3:32 PM, six settled ordinary requests returned one event
each and failed inside optional native EV publication. Their pull records
had no accepted receipts. The normalized source transaction had rolled back
along with the proposed native snapshots. At 3:35 PM, the database had
189,834,217 physical bytes free and its protected runway calculation left no
space for the optional native inserts. The logical snapshot budget still had
more than 150 MiB free. Keep the protected runway intact, isolate the optional
native snapshot write, and commit the exact sportsbook input with an explicit
valuation reason when the native write cannot fit.

### Receipt-preservation release

The guarded workflow installed `3452f4da68290610e1e4c17f30dddc8495f4bbc8`
on web, collector, and archive with migration 137. Optional native EV writes
use a savepoint inside the ordinary SGO transaction. When the native write
hits a known capacity guard, roll back the incomplete native changes and
record the reason on the current offer. The outer transaction still commits
the exact sportsbook receipt and quotes. Keep the venue price visible and
retain an earlier EV as history. An accepted withdrawal takes precedence.
Later native evidence can publish the calculation with the accepted line.
[Guarded release and CI](https://github.com/dock108dev/predict/actions/runs/47566851142)

Final CI passed 385 portable tests and 28 subtests, 99 PostgreSQL 16 tests
and 13 subtests, 41 Chromium tests and four subtests, and the proxy checks.
The disposable 396-offer fan-out reached SQL commit in 2.46 seconds from
receipt. Twelve independent, shape-matched ordinary receipts with competing
native writes committed within 0.784 seconds of receipt in the separate
disposable replay. The exact browser regression covered confirmation,
material odds changes, withdrawal, mismatched references and expired depth.

The final revision accepted an ordinary SGO response at 3:47:42.173 PM
Eastern in the same pressure condition that previously rolled back six
receipts. The commit was observed by 3:47:46.567. The durable source receipt
and exact normalized quote survived. Dashboard and Follow showed Boston
University −8.5 on Polymarket US at 53¢ at 1149 px and 390 px. Both labeled
live EV as deferred by the storage limit and showed the previous −4.03%
under Last calculated EV. The final revision also showed an available
calculation for Eastern Washington at Northern Colorado, Under 154.5 on
Polymarket US, at 48¢ and +5.52% on the $25 basis in Dashboard and Follow.
Data reopened a saved confirmation with the same price and EV at both widths.
Browser, SQL and original-response evidence is under `.local/price-flow-app-qa/`.

At 4:12 PM the final revision also published New Hampshire at Boston
University, Polymarket US Under 136.5, at 47¢ (+113) and +1.76% EV on a $25
stake, with fees excluded. The venue source change was 4:12:24.900582 PM
Eastern and the collector received it at 4:12:25.293096. The snapshot was
written at 4:12:26.646700. A separate read-only SQL statement still saw the
preceding head in a statement started at 4:12:28.553968 and observed the
committed update by 4:12:28.940440. Signed-in Follow showed that revision
at 4:12:29.126 and both Dashboard and Follow showed it by 4:12:30.523.
The venue increase was in executable depth. The 47¢ ask and the EV remained
the same. The committed sportsbook line kept its 3:46:32 PM price timestamp
and 3:47:42.173208 PM confirmation timestamp. The independent SQL read gives
an upper bound for commit and the browser samples give observed visibility.

The 3:50 PM protected window committed 10 of 12 captures on time. Oral
Roberts at Arkansas and USC at Oregon were refused before paid dispatch by
the research retention guard. In that same window, Texas at Georgia had a
provider receipt at 3:50:06.132 and a durable commit observed at 3:50:27.863,
before 3:51. Signed-in Data opened the exact late capture. The raw archive
verified the SHA-256 of its 843,763-byte response.
The ordinary original-response archive was already at its 16,384-entry cap.
Normalized working receipts continued to commit. The protected
original-response archive recorded zero gaps after the 3:50 window.

At 3:57:47.965 PM the final collector entered maintenance. Docker recorded an
exit with status 1 at 3:58:01.728 and started the replacement at 3:58:01.897.
It accepted an ordinary SGO receipt at 3:58:27.512, and the publication
clocks for Kalshi, Novig and Polymarket US advanced by 3:59:06. The earlier
2:36 PM maintenance interval independently demonstrated a clean exit.

### Completed hosted hour

Observed the exact final revision from 3:45:36 to 4:45:36 PM Eastern on
December 5. Web, collector, and archive were healthy at close. Three
supervised maintenance handoffs restarted the collector. The highest
sampled ownership was one, with one sample at zero during a handoff.
One of 121 samples timed out on the native offer table during the last
maintenance rewrite. The next sample showed the replacement running.
Database headroom was about 124 MiB at the tightest successful sample and
169 MiB at the closing sample, under the existing 4 GiB cap. At close, the last
working SGO receipt was 4:44:13.836 and all three native venues had published
within the previous eight seconds.

The hour committed 26 ordinary working receipts. Two of them committed
through the native storage fallback, which affected 12 offers and left two
with the reason still active at close. The sampled counters recorded three
ordinary turns and two discovery turns yielding to T−10. One ordinary turn
expired while a request was in flight. No discovery walk was accepted in
this hour. The final forecast called for one discovery walk every 3.5 hours.
The budget and rotation checks exercised affordable partial
discovery walks in the disposable tests.

Fourteen of sixteen naturally due T−10 captures committed before their
deadlines. All three 4:20 PM targets and the 4:35 PM Temple at Pennsylvania
target followed the first window's ten timely captures. The two earlier
retention refusals used zero objects. All 80 baseline checkpoint anchors and
the nine fingerprints of the 15-record pinned export matched at close. The
protected raw archive held 24 entries with no recorded gaps. The ordinary
raw archive remained at its cap. Normalized Last seen evidence advanced to
4:44:13.836 with 140 current event records.

The hour settled 80 objects in 47 successful requests with no new held or
interrupted charges. Of those, 18 objects covered settlement outcome checks.
The authenticated meter at 4:46 PM returned 83,081 of 100,000 objects with
no reset timestamp. The ledger agreed with that total. It retained the
prior 155 interrupted objects and the 5,000-object buffer, leaving 11,764
available before the 95,000-object ceiling. The operating-day plan was
1,730 objects, with 351 charged on December 5 through the closing sample.
December 12 Eastern remains the planning date. When the provider omits its
reset timestamp, opening a new billing window requires two authenticated
zero observations and clear admission guards. The reset path passed in
disposable fixtures. The actual December provider reset is pending.

Read-only hosted samples, receipt and ledger totals, and continuity evidence
are retained in `.local/price-flow-20261205/`. The signed-in offer chronology
and protected Data witness are retained in `.local/price-flow-app-qa/`.

## Source limits and capture history

The Dec 4 ten-minute audit found two different availability failures. In the
retained browser sample, focused Dashboard reads returned 96 busy responses
among 220 responses. A scoped read failure could downgrade every visible row
even while a prepared board existed. A separate eligibility query timed out.
Some exact Novig books also reached the database after their execution evidence
had expired. On Data, 41 of the first 50 markets had no saved price. Of those,
26 were refused by retention and 15 contained only working observations. The
ordinary original-response archive was at its 16,384-entry cap. Both ordinary
SGO and protected checkpoint receipts arrived during the audit.
Private evidence is under `.local/predict-data-audit-20261204/`.

The owner selected uniform working SGO refreshes across the existing active
window. Follow consumes committed data. Data should expose the first saved
scan within 24 hours, one replaceable Last seen record for an accepted material
update, and the protected T−10 capture. A new Last seen price uses the already
accepted receipt and does not replace either fixed capture or schedule a second
request. The retained account meter and ledger govern budget admission. The Dec 4
9:55 PM ledger left 8,138 objects after the account reserve and interrupted
exposure were counted. Predict's 300-per-15-minute and 16,800-per-day operating
ceilings still apply when lower account limits permit.

Use official venue evidence for native prices, executable depth, settlement and
fees, and SGO for schedule, sportsbook references and an independently labeled
history. Reuse synchronized streams where the installed access and recovery are
qualified. Keep request, receipt, commit, and visible update intervals separate
from provider source clocks. The [source and storage contract](../../native-trading.md#source-authority-and-capture-policy)
lists the documented limits and current credential dependencies.

### December 4 hosted rollout and one-hour audit

Web, collector and archive ran `14ad64313c6556f32f306c971faf38a41bb7f6d2`
with migration 136 throughout the 10:39:24–11:39:24 PM Eastern audit. All
roles were healthy at close. The guarded release passed 507 portable tests,
141 PostgreSQL tests, 56 Chromium tests and the private proxy checks. The
initial Last seen query exceeded its 125 ms deadline in pre-release stress.
The indexed query passed 59 fixture pages with 46,368 quote observations.
Its slowest Last seen stage was 69.7 ms on a 16-game page.
[Guarded release](https://github.com/dock108dev/predict/actions/runs/47473798364)

- **Dashboard reads.** Signed-in Chrome retained 204 successful focused reads
  with a 1,272 ms median. Both bounded hosted read bursts reused the same
  prepared version for concurrent readers. All 14 successful reads and both
  conditional requests ran without provider calls or scheduled calculations.
  PostgreSQL still logged five scoped eligibility statement timeouts during
  the broader hour. A Data preparation timeout recovered on the next build
  61 seconds later. The two-vCPU host reported zero idle CPU in 287 of 352
  ten-second samples.
- **Working SGO refresh.** Median wait past due was 5m 33s and the maximum
  was 10m 20s across 84 attempts that became due in the current collector
  process. Median HTTP time was 298 ms across 69 sampled completions. Each of
  103 inspected exact requests returned all three requested event IDs and
  carried a cursor, which the current code labels partial. Completeness of
  requested events and completeness of market and bookmaker scope are separate
  measurements. SGO admission was ready in all 119 half-minute samples.
- **Executable depth.** At close, 1,101 of 1,107 priced offer heads required an
  execution recheck. Four had modeled EV and one Polymarket US offer was
  positive. Sampled Novig books passed their five-second evidence deadlines
  before admission. Fresh Kalshi HTTP receipts still carried expired terms.
  The near-start bucket was empty in the midpoint and closing witnesses.
  ProphetX still requires production Affiliate access and tournament IDs.
- **Capture history.** Last seen reached 139 event slots and 4.98 MB of logical
  payload. Ten of 12 tracked events advanced in place. All 80 fixed checkpoint
  anchors and all nine fingerprints for the pinned 15-record export matched.
  There was no eligible T−10 dispatch in the hour. Shared research storage
  closed with 349,254 unreserved bytes. The ordinary original-response archive
  remained at its 16,384-entry ceiling and recorded 208 additional omissions.
  The protected originals had zero archive gaps. Owner controls and budget
  limits matched the pre-release state.

Private evidence is under `.local/predict-source-architecture-20261204/` and
`.local/predict-data-audit-20261204/`. The remaining reliability work is to
reduce shared admission delays, correct the exact-request cursor status,
recover storage runway and observe an eligible near-start T−10 capture.

### December 5 sportsbook intake incident

The last accepted SGO receipt before the incident was 1:02:13 AM Eastern.
By 10:55 AM, the shared research ledger was 14,200 bytes over its cap while
the ordinary-intake reserve still had 38.4 MB free. The admission code
refused the paid request before dispatch. A wholly covered ordinary receipt
now uses that reserve even when shared research is full. It still needs
physical database and disk runway. The shared logical allowance increases by
32 MiB to cover the measured 15 MiB of top-ups for the next protected group
and near-term writes under the same physical cap.

The native writer also deferred once its remaining physical database space
fell below the next protected group's approximately 191 MB reserve. The
existing measured, bounded compactor now considers native offer and snapshot
tables, where this incident found reusable space. The protected reservation
and 4 GiB physical ceiling still apply.

Venue counts use market inventory. Board coverage uses offer sides, including
offers that need an execution recheck. The Dashboard reports the latest
feed response and the last saved priced book separately. A committed
Polymarket US stream gap invalidates older stream images even while the
native writer cannot store individual gap snapshots. A new exact book can
recover eligibility. An SGO cursor does not by itself make a complete set of
explicitly requested events partial. Individual odds keep their own clocks.

## Predict landing pages and prepared data

The owner's lead and pod own the hosted Dashboard, Experiments overview, By day,
and Data as one implementation and release. Each default screen answers its main
question on first view, using a prepared result. The December 4 signed-in
Chrome walkthrough from 8:26 to 8:36 PM Eastern is the production baseline.
`df55be212a7b08138a51bc65dd3dc1a44b468efe` was installed with migration 135;
recheck the running revision against `main` before integrating the existing
local Dashboard and Experiments work.

An untouched Dashboard issued six full reads in 79 seconds. Each ran for about
12 seconds, with three HTTP 503 responses and three browser cancellations.
PostgreSQL timed out in full eligibility. The board eventually painted on the
last visit, placing an 18 h 47 min old Novig quote first as Live EV. Data's
first market-list read timed out and its second took 9.07 seconds. A successful
read held a paging transaction for about two minutes, and the first historical
row was a November 28 EV outlier. The host was at zero idle CPU in 85 of 96
five-second samples, including quiet user periods. Experiments fetched first
decisions 30 times in 61 seconds while showing the same 26 decisions. The
By day table reported a December 4 replay failure below the capture audit.
Browser and server receipts are under `.local/dashboard-runtime-20261204/`.

The landing pages should show usable current prices and quote age, the actual
campaign result and coverage, outcomes by date, and recently saved markets and
capture time. Build these views independently of browser traffic. Keep genuine
failure, aged evidence, incomplete coverage, no qualifying result and zero
rows legible. Continue exact quote updates and preserve history, controls,
provider budgets, reservations and protected checkpoints. Finish local and
hosted verification on the released revision through the existing CI path.

The implementation uses one background read lane and private, versioned first
views. A web request reads a completed version. Market history pages within that
version and opens exact captured inputs on demand. Dashboard uses the committed
exact-update stream independently of the board build. Experiments and By day use
the same published campaign result, with a separate population for timely
first decisions and a dated result for each saved replay. PostgreSQL remains the
authority for original evidence, controls, and immutable campaign results.

### Installed verification

The ten-minute hosted walkthrough used `de4f3e446fd5cefaf204f75eac20fee880873151`
on healthy web, collector, and archive roles, with migration 135. The exact
release passed 384 portable, 86 disposable PostgreSQL, and 49 browser tests plus
the private proxy check. The preceding `4ce2fd9f` release first timed out awaiting its SSH
receipt. The retry reused the exact images and recorded the manifest. Its
signed-in preview exposed several stale HTTP quote claims, raw IDs on cancelled
Data captures, and repeated identical Experiment publications. The corrective
release uses each finite venue book's execution deadline, looks up missing game
names by exact source-event identity, and reuses the same Experiment version
when its result is unchanged.
[Prepared-data release](https://github.com/dock108dev/predict/actions/runs/47465772226) ·
[Preceding release and retry](https://github.com/dock108dev/predict/actions/runs/47464581673)

The signed-in Chrome first responses and visible checks below are from the
December 4 hosted walkthrough. Visible timing includes browser automation's
observation delay. The 1113 px desktop and 390 px phone layouts both presented
the main result before an offer, filter, or audit was opened.

| View | December 4 baseline | Hosted main response, desktop / phone | Hosted action to visible, desktop / phone |
| --- | --- | --- | --- |
| Dashboard | 15.55–17.22 s completed separately. Six unattended full reads in 79 s timed out or were cancelled. | 590 / 594 ms | 3.34 / 2.14 s |
| Experiments | 30 first-decision reads in 61 s with the displayed count unchanged. | 254 / 248 ms | 2.28 / 1.64 s |
| By day | Capture audit preceded the dated results. | 250 / 245 ms | 1.72 / 1.69 s |
| Data | Initial timeout, then 9.07 s and a paging transaction that stayed open for about two minutes. | 256 / 255 ms | 1.95 / 1.32 s |

From 9:13:43.645 through 9:23:43.694 PM Eastern, 802 SQL activity samples
showed one preparation session at most, zero sampled browser-triggered full
landing builds, and zero Data paging transactions. Dashboard's first desktop
visit made one prepared read and two 304 checks in 85 seconds. Its 59 scoped
update reads served committed changes. Experiments made six 304 checks in
66 seconds. Data made one landing read in 63 seconds of untouched desktop use.

The worker checks Experiments every 5 seconds, Market history every 60 seconds,
and Dashboard every 90 seconds, measured from each completed turn. The window
recorded Dashboard builds of 1.73–7.76 seconds at 289–335 kB, Market history
builds of 458–854 ms at 219–223 kB, and changed Experiment publications of
46–253 ms at about 30 kB. Both Dashboard and Data yielded during protected
capture. CPU had zero idle time in 76 of 120 five-second samples, compared with
85 of 96 baseline samples. The trace records real collection load alongside the
producer and request paths.

Dashboard showed price and expired-size recheck on arrival, then restored live
size when a new venue confirmation arrived. Two naturally committed Polymarket
US book changes joined the visible browser rows to exact snapshot revisions.
Their stored-snapshot-to-observed-frame intervals were 3.91 and 6.78 seconds.
Follow matched the current 48¢ Dallas +8.5 quote. The retained Novig 40.5¢ to 46¢
contradiction passed the exact adoption and history regression in disposable
PostgreSQL. The later 46¢ ask had no ordinary hosted commit witness for that
occurrence. Market history showed named recent captures, held the same version
through next and previous, and restored the first row.

The Dec 4 replay initially hit its retention limit and kept the 6:53 PM run.
Ordinary work saved the 9:06 PM replay and later published its grade result.
The earlier run remains in history. At first load, the shared campaign result
showed 0 of 57 usable saved games, 54 blocked, and 3 awaiting capture. The 9:20
PM checkpoint committed at 9:20:12.816 before its 9:21 PM deadline. The exact
first decision persisted at 9:21:02.282 as evidence blocked with unmatched
inputs. The open overview showed 29 blocked first decisions by 9:21:42.338.
The saved-coverage denominator and the first-decision ledger use their own
reporting windows. The pinned 15-record export retained all nine stable hashes.

Private evidence is under `.local/landing-views-20261204/`, including the
signed-in per-page timings, protected-window SQL trace, exact update joins,
installed role and schema proof, and both release receipts.

### Landing page design review

The shared shell supplies grid-aligned gutters, navigation spacing, keyboard
focus, and static loading lines. The four views place their loading silhouettes
where their results appear. Empty and unavailable states show a relevant
recovery action. Dashboard keeps saved EV dates compact while preserving the
exact evidence link. Experiments and By day lead with the result without an
extra summary border. The Chromium design checks exercised loading, genuine
empty, and unavailable states at 1113 px and 390 px, with no document overflow
and a minimum sampled foreground contrast of 6.75:1 across 174 text samples.
Evidence is in `.local/landing-views-20261204/ui-rules-local/`.

The hosted web role now runs `810f95887ef8b93c90f56ff9fe37407ac0817890`.
Collector and archive still run the same `de4f3e44` images and containers.
The web-only release passed the private proxy check, 172 portable tests, five
disposable PostgreSQL tests, and 65 Chromium cases with two optional WebKit
cases skipped. In signed-in Chrome the four routes showed their primary results
at 1113 px and 390 px, with no document overflow. Data went from rows 1–50 to
51–100 and back. The same prepared Experiment and Data versions were ready on
both sides of the web restart. Migration 135, source and storage controls, and
all nine hashes of the pinned 15-record export matched. The pinned export made
zero provider calls. Final proof is in `hosted-ui-810f9588-check.json` and
`hosted-ui-continuity-check.json` under the landing-page evidence directory.
[Interface release](https://github.com/dock108dev/predict/actions/runs/47467750377)

## December 4 Dashboard and Experiments usability

The signed-in Dashboard on `df55be21` aborted its first request after 12 seconds
and showed the generic live-offer error. Independent ordinary requests for the
same 50-row page completed in 15.55–17.22 seconds. The retained 7:42 PM Eastern
read had 9,611 priced offers, 556 with an eligible reference after the price and
size filters, 539 ranked bets and 86 positive offers. Eligibility, valuation and
schedule reads took 6.77 s, 3.78 s and 2.36 s. Admission took under a millisecond.
The first Novig row combined a book confirmed 17 hours 43 minutes earlier with
a sportsbook reference checked that evening. Its stored Under 36.5 ask was
40.5¢ (+147) on sequence 1188. The ordinary Novig detail and complete catalog
both showed 46¢ (+117) around 7:44 PM Eastern. With the same fair odds, the
change crossed from positive to negative estimated EV before fees. The older
publisher kept the detailed book whenever a catalog member arrived. A newer
ordered Novig catalog ask can now replace a contradictory top price using
only that catalog's evidence. Matching or older catalog prices preserve the
detailed ladder. The scheduled reason this exact market missed a new detailed
read remains unknown.

The local web process now prepares the default Dashboard in a bounded read-only
loop. Ordinary first-page requests share the completed image. An expired or
failed refresh retains dated prices, and the UI marks execution size and EV for
recheck. Novig's own book validity now governs executable sizing in Details,
Follow and the pair check. A ranked estimate retains its price and distinct
confirmation time after that validity ends. Exact focused reads still confirm
tracked offers. The first screen keeps search, view, quote age, odds, EV and
available size accessible. Filters and coverage expand when needed. Custom
searches and later pages use SQL.

The managed Mac app separately hit a missing-table error on schema 104.
A private pre-migration dump was checked, all 31 pending migrations applied,
and the runtime and command fingerprint matched. The restarted beta at
`127.0.0.1:8786` serves the retained-state routes and prebuilt Dashboard.
Its database has zero current market heads and campaigns. The hosted collector
remains the acquisition owner. Chromium replayed the actual hosted board at
390 and 1280 px with preserved quote and reference clocks.

Experiments now summarizes first decisions, evidence and deadline outcomes
above trades. The installed December 4 sample showed 19 first decisions,
12 evidence failures, three sportsbook capture failures, four decision
deadline misses, zero verified passes and zero paper trades. The 3:50 PM
Eastern task refused its research reservation before dispatch. Three of the
four 6:50 PM misses had committed source and official evidence. The fourth
also missed the official freeze deadline. Concurrent collector lock failures
do not identify the exact per-game wait.

Novig's public payload exposed phase-specific fees while deprecated flat
fields repeated the live rate, causing 1,075 fee exclusions across 35 audited
games. The local collector reads the pregame phase and prices a new multi-order
fill at its volume-weighted price with one rounded fee. Saved legacy pricing
keeps its original contract. [Provider fee contract](https://docs.novig.com/api/concepts/fees#read-the-rate-from-the-market)

The improvements run locally. Hosted evidence measures the existing image
and supplies browser replay inputs. Hosted saturation, capture capacity and
decision timing still need operating evidence on a deployed candidate. Local
evidence is under `.local/dashboard-runtime-20261204/` and
`.local/experiment-quintessence-20261204/`.

## Active assignment: publish the official-liquidity experiment's first decision on time

The December 3 baseline is `f89c9f1827c4d6d9caa308e61bf816d5f4e2a8d7`
on `main` and in the three healthy installed roles.
[CI recovery](https://github.com/dock108dev/predict/actions/runs/47233721806)
recorded the installed digests. Use the active Win $25 Official Liquidity
campaign `ddce527031ed1cbc3761b5010b7e942a1ca7cfddd950867bf3cf70eb891b0d3d`
with its inclusive December 3, 7:50 PM Eastern cutoff. The prior campaign
retired at that cutoff and its saved runs remain available.

All 12 7:50 PM source checkpoints committed by 7:51 PM. Their official inputs
were staged before 7:50 PM. The first post-checkpoint campaign replay showed
12 missing, and the 8:35 PM replay included all 12. At 10:05 PM, the nine
9:50 PM official records were already published and still showed as missing
in the campaign. Its 10:12 PM replay picked them up. At that check the campaign
had 25 partial, zero missing, one pending and zero paper trades. The checked
evidence identifies same-slate publication ordering, shared writer contention,
and the 15-minute replay cadence as separate delays.

The lead owns capture publication, exact per-game decision delivery, signed-in
verification, and deployment of the integrated change. Publish a game’s matched
base and official evidence when its protected capture allows, then make the
committed receipt drive the first paper decision. Keep the frozen inputs,
decision timestamp and first outcome durable so later research replays can
change sizing or selection rules against the available evidence. Record input
failure, a completed pass and an internal decision deadline miss distinctly.
Preserve the existing T−9 source commit deadline, quote expiry, storage guards,
venue and sizing rules, campaign history, and acquisition controls.

Reproduce the observed 12-game burst in disposable PostgreSQL with shared
writer contention, an overlapping protected capture, and duplicate or retried
publication. Use retained inputs where available and label synthetic load. Trace
the exact capture, first decision commit and first visible Experiments outcome
through one naturally due installed wave. Report first-pass timing and any
misses independently from later replay recovery. Dashboard performance and R2
retention remain separate assignments. Evidence is retained under
`.local/win25-reset-20261203-1950/` and `.local/dashboard-watch-20261203/`.

### December 3 baseline trace

Upstream `main`, the three healthy installed roles, and CI run `47233721806`
all matched `f89c9f1827c4d6d9caa308e61bf816d5f4e2a8d7`. For the 7:50 PM
wave, source commit witnesses ran from 7:50:08.969 through 7:50:46.301 PM
Eastern. The 12 expanded official envelopes totalled 24,300,408 staged bytes.
SQL recorded the official rows from 8:01:48.219 through 8:16:29.367 PM.
The 8:15:48.494 PM replay snapshot missed two rows that reached SQL before
that replay finished. The 8:35:21 PM campaign observation included all 12.
The nine 9:50 PM official rows reached SQL by 10:00:31.061 PM. The 10:05:32
PM campaign still showed nine missing, and the 10:12:25 PM observation
included the nine. The earlier runs and first-cutover history remain saved.

The recorded source deadline and its 30-second visible-outcome benchmark
are per checkpoint. The production timing check follows the first eligible
naturally due wave through signed-in Experiments paint, then records the
per-game clocks and any missed or failed outcomes. The first due checkpoint
listed during baseline verification was December 4 at 3:50 PM Eastern.

### First-decision implementation and qualification

Candidate `939054178268609baeae3ab189fff4df57854249` is on `main`.
The [guarded release](https://github.com/dock108dev/predict/actions/runs/47262044745)
deployed this exact revision on the healthy web, collector, and archive by
10:56 PM Eastern December 3. The migration 135 epoch is 10:55:29.905 PM.
Hosted validation passed 533 portable, 68 PostgreSQL, and four Chromium
checks, plus 30 subtests. CodeQL passed for Python, JavaScript, and Actions.
The [normal push](https://github.com/dock108dev/predict/actions/runs/47262045757)
passed checks and published the images. Its host handoff refused the pending
schema and left the running services unchanged. The previous
[guarded run](https://github.com/dock108dev/predict/actions/runs/47261806392)
was cancelled before deployment when a browser case found that a poll could
collapse an overlapping checkpoint before its first visible frame.

Each ready game can commit its exact original and official envelope together
after the timed sportsbook commit is witnessed. The worker prices from that
committed pair and appends one outcome for the campaign, game, schedule, and
checkpoint target. The normal Experiments screen reads it automatically. The
daily replay and grader keep their saved results and their own timing. The new
ledger starts prospectively at migration time.

The core implementation passed 533 portable, 68 PostgreSQL, and four Chromium
checks, plus 30 subtests. The reconstructed 12-game pressure test uses the
observed 24.3 MB expanded stage sizes and 1,376 auditable candidate counts.
An overlapping protected capture and the shared writer initially held
publication. Eleven games reached a first outcome before the slow game's
source commit. All 12 decision rows were observed committed by T−10 plus
6.068 seconds. The fixture trade was decided at +5.919 seconds with a +29
second quote expiry. The expired case stayed a pass. The final browser fixture
showed both outcomes on the same normal poll for two protected targets two
seconds apart. First paint was T−10 +6.590 seconds for the trade and +4.590
seconds for the pass. The predecessor failed this distinct-target visibility check.
A late replay recovered a qualifying trade while the recorded live outcome
stayed a deadline miss. The fixture also preserves a source HTTP failure and
an official evidence failure as separate outcomes.

Twenty-one exact compact envelopes from the two December 3 production waves
were integrity-checked. The older expanded stage bodies had already drained.
The reopened compact envelopes contained zero qualified candidates and zero
validated pass controls. Reconstructed timing, known trade evidence, and the
read-only retained-input checks are in `.local/paper-first-decision-20261204/`.

The before and after SQL comparison matched all 85 saved-run payload digests
across the three official-liquidity campaigns. Campaign configuration,
creation and retirement clocks matched. Collection reported dispatch enabled,
no source pauses, and no Stop. Hosted receipts and the installed schema
check are in `.local/win25-first-decision/`.

The signed-in production preflight showed the First paper decisions panel
and its audit link at 10:56:18 PM Eastern. The active campaign endpoint
returned HTTP 200. Its first live row is due with the next eligible protected
capture, Jarvis Christian at Prairie View A&M, December 4 at 3:50 PM Eastern.
The early capture is complete. The source deadline is 3:51 PM and the first
visible benchmark is 3:51:30 PM. The read-only observer is armed and will
write the result here. Its 5:50 PM fallback runs only if the first wave yields
no timely auditable pass or trade. A one-time follow-up in the same task reads
the observation receipt. The preflight screenshot and observer receipts
are in `.local/paper-first-decision-20261204/`.

<!-- win25-first-decision-observation -->

## December 3 cleanup audit remediation assignment

The read-only audit baseline was `939054178268609baeae3ab189fff4df57854249`.
The lead owns implementation, pod coordination, integration, and verification in
the existing `main` checkout. Recheck the installed revision and the two active
live assignments before starting. Preserve the first-decision observer and its
receipts, the active campaign and saved runs, protection and accounting records,
and the existing Stop and source-pause choices.

- Make migration dumps safe to publish and make R2 retirement depend on valid,
  verified recovery points. Surface database backup deferrals and rehearse
  isolated recovery with the independent accounting state reconciled before
  collection can resume.
- Supervise first-decision dispatch and distinguish evaluation, committed SQL
  visibility, and first visible frame. Preserve immutable per-target outcomes,
  protected capture priority, and independent daily replay and grading.
- Qualify the portable, SQL, and browser lanes and their focused selectors.
  Resolve the current extended-suite catalog and formatting failures. Check
  effective GitHub rules and measure duplicate candidate work before proposing
  any release-policy or validation-reuse change.
- Restrict web writes to the filesystem state it owns, sanitize unexpected
  acquisition failures, and verify the current PostgreSQL and proxy boundaries.
  Reconcile Next Steps, operating guides, and authoritative decision values.
  Extract oversized responsibilities where a tested boundary supports it.

Close each finding with evidence on the integrated revision. Record local,
hosted, and natural operating evidence in this queue when each is available.
The naturally due first-decision observation and the Dashboard delivery target
retain their own acceptance evidence. Continue independent engineering if live
traffic or a production authority dependency leaves a gap.

### Remediation evidence

The Mac checkout, upstream `main`, and three healthy installed roles initially
matched `939054178268609baeae3ab189fff4df57854249`. The queue was the sole
working diff. The existing first-decision observer was still armed and had
four preflight and history receipts, with no captured live outcome yet.

| Finding | Disposition and evidence |
| --- | --- |
| Interrupted dump and R2 drift | The guarded release writes and flushes a hidden partial file before publishing its final name. A killed `pg_dump` left a published partial on the predecessor. The uploader now validates legacy archive contents and streams SHA-256 over the remote ciphertext and sidecars before retiring a point. Regressions cover equal-length drift, interrupted pair deletion, and upgrading with a partial retirement plus only two qualifying replacements. The job reports a block with its reason and last eligible upload verification time. |
| First-decision worker and clocks | In the real worker entry point on disposable PostgreSQL 16, a dispatcher thread died while a grade committed and two decisions stayed pending. The supervisor now logs a safe diagnostic and recovers those targets while grading continues. The reconstructed browser wave witnessed a trade at T−10 +5.546 s evaluation, +5.556 s independent SQL visibility, and +7.347 s first frame. The overlapping pass measured +4.564 s, +4.572 s, and +5.347 s. Protected capture, ambiguous commit retry, expiry, and daily replay are exercised separately. Migration 135 stays intact and Experiments reads its deadline from the API. |
| Collector files, diagnostics, and proxy | Managed Compose keeps the same state paths and gives web a read-only mount. The collector keeps writable ledger and staging authority. An acquisition regression reproduced a raw exception in stored details, and a Data regression reproduced a historical raw exception in an API response. New writes use safe reasons and retain operational evidence. Data projects historical reasons safely while preserving the originals. Disposable PostgreSQL qualified dedicated grants. The installed 2.6.2 Caddy accepts `basicauth`, rejects `basic_auth`, and has the local admin listener used by systemd reload. The installed roles still use the legacy PostgreSQL identity. The dedicated role cutover has its own explicit authorization in the Hetzner procedure. |
| Focused and extended checks | The catalog now owns first-decision portable and SQL fixtures. A standalone pytest run reported two win-target skips. The focused source-only run executed both cases in PostgreSQL-backed Chromium, and Full evidence requires their separate report. Source-only first-decision and offsite preflight passed with the selected regression modules. Effective `main` rules reported zero rules and no classic protection. The matching historical push and guarded runs selected identical targets and repeated about 54 and 69 seconds of preflight. Cross-run reuse stays disabled. Their deployment outcomes differed and there is no cross-run check for a changed installed base or changed required coverage. |
| Guides and maintainability | Repaired the Next Steps links and the stale UI design anchor. The maintained doc checker now verifies heading fragments. The workspace, paper, storage, and Hetzner guides describe the active campaign, decision ledger and daily replay, and off-host restore and accounting. Dashboard delegates the posted win-target rendering to a dedicated asset. The phone and split-view checks cover all three choices, supported and insufficient depth, and API rejection of an out-of-contract amount. |

The Dashboard options intentionally mirror the posted-target API policy so the
first click needs no configuration fetch. The browser regression compares the
visible choices with accepted and rejected POSTs. The browser's independent
30-second first-decision constant was removed. The immutable migration still
enforces the original decision window on stored rows. The remaining Dashboard
module owns refresh, focus and exact inspection together. The native Dashboard
SQL read/quote module and the depth execution module retain their transaction and
bounded cashflow cases. The acquisition worker retains its protected dispatch
and settlement flow. A second extraction would expand those regression surfaces
without resolving an audit failure. Win-target and delivery browsers share the
native-book and pregame SQL fixtures, and the first-decision browser uses the
protected wave fixture. Keep those consumers in disposable PostgreSQL and their
reports independent from the portable lane.

The Compose rehearsal upgraded the existing web mount, replaced web, restarted
the collector, and rolled back. It retained the SQL Stop acknowledgment and
source pause and the ledger's two charged and three held objects. Web received
`EROFS` opening the ledger for write, while the collector kept write access.
Signed-in Chromium through Caddy reopened a historical failed pull and downloaded
the exact retained original with its matching SHA-256. The standalone proxy
smoke confirmed anonymous Data returned 401 and foreign Origin returned 403.
The upstream received the rewritten local Host and Origin without Authorization
or Cookie. Evidence is under `.local/predict-audit-remediation-20261203/isolation/`.

The first-decision wave evidence is under `.local/cleanup-audit-paper-20261203/`.
The consolidated local and focused source-only receipts are under
`.local/cleanup-audit-20261203/`. The signed-in 390 px natural Dashboard preflight
found four current exact NBA offers and a working Follow on the baseline.
It made eight passive reads with zero provider requests or calculations.
The first preflight had no contemporaneous source-to-frame observation.

Recovery used the actual verified R2 sidecar for the December 3 daily point.
Its 1,823,487,955 ciphertext bytes matched SHA-256 in a streaming read, and the
matching off-host copy restored in an empty UTF-8 PostgreSQL 16 cluster. The
restored database contained 12 campaigns, 431 saved runs and 5,027 result
reports. The exact 134 migration digests matched before applying 135 forward.
After role provisioning, the ordinary `predict_web` app returned HTTP 200 for
health, Experiments and the campaign index. No collector started.

The separately archived quota state still had 20 uncertain attempts covering
55 units of exposure, and it predates the active SGO window table. The current
ledger snapshot had a different unresolved reservation population. In a
disposable restart, retaining seven held objects prevented unsafe window start.
An empty ledger against the same provider usage would have missed those holds.
Recovery therefore requires the latest quiesced accounting and staged receipts
to reconcile against SQL before enabling dispatch. Evidence is under
`.local/predict-audit-backup-20261203/`.

The final focused backup run passed 99 cases and the integrated source-only
offsite run passed 315 portable cases. The combined preflight passed 571
portable, 96 PostgreSQL 16 and 50 Chromium cases before the last offsite
negative control was added. The Mac restarted the ordinary web app on port
8786 and Chromium opened Dashboard, Data, Experiments and Settings. The
existing remote-owner marker keeps collection on Hetzner.

Hosted Full validation surfaced stale contract fixtures after the catalog and
format checks passed. Its global history name filtered the authored ordinary CI
runs out of seven reporting tests. The history settings now apply only to the
advisory step that reads them. The next hosted quality report passed all 341
reporting cases with no skips. Extended fixtures also needed the current
read-only accounting call, explicit replay authority for retired Odds API
inputs, the exclusive native quote deadline, a refusal cap between the measured
evidence sizes, and the visible More filters entry point. The underlying
retention, authority, timing, and data-read assertions remain covered. The
initial failed reports are retained with the focused regression results.

[CI run 47266620535](https://github.com/dock108dev/predict/actions/runs/47266620535)
installed `d3a82cd93102e8b504caaaf4188068a2b3900617` on all three healthy roles.
Web had a read-only state mount and collector retained write access. All three
campaign configurations and 85 prior saved-run payload hashes matched. The
installed uploader's database, job, and transport files matched source SHA-256.
Signed-in Experiments showed the First paper decisions panel and saved history.
The exact installed Dashboard pilot had four visible NBA offers and an open
Follow, with 27 successful passive reads and no provider calls or calculations.
No eligible material receipt fell inside this scope. The natural delivery target
still needs an eligible receipt and frame. Pilot evidence is under
`.local/cleanup-audit-paper-20261203/dashboard-integrated.Zzvk38/`.

The completed local offline diagnostic executed 566 checks and exposed nine
failing modules. The repaired fixtures cover the single-argument accounting
projection, shared Dashboard SQL snapshot, retired aggregate selection, the
native expiry boundary, and fee examples at the original price clock. The
last six fixture modules passed together with 67 tests and 32 subtests.
The shared retained-board repair passed 36 PostgreSQL cases including the
selected-input, result-dependency, and Dashboard consumers. It supplies the
historic scope only in the retained fixture. The ordinary installed provider
selection stays current. The original Full artifacts remain available for the
failing reports, and the superseded release was cancelled before deployment.

### Installed integrated revision

[CI run 47268247803](https://github.com/dock108dev/predict/actions/runs/47268247803)
deployed `df55be212a7b08138a51bc65dd3dc1a44b468efe`. Web, collector, and
archive reported healthy with that exact image revision. Focused preflight
passed 471 portable, 112 PostgreSQL, and four Chromium cases. The release
passed private-proxy checks and the host acknowledged the rollout in 54.444 s.
The actual web and collector state mounts were read-only and writable,
respectively. All 85 saved-run hashes and three campaign configurations still
matched the baseline. Applied migration 135 retained its original checksum and
epoch. Dispatch was enabled with no Stop or source pauses, matching the base.

The ordinary R2 service completed its first job with the repaired uploader
with three qualifying backups, no pending retirement and no integrity block.
Its last verified time was December 3, 10:57:22 PM Eastern. The retirement and
drift fault checks used disposable storage. No live retirement was due in
that job. Exact uploader and host receipts sit in the local audit directory.

Signed-in Experiments passed on the installed revision. The same natural
observer is armed for December 4 at 3:50 PM Eastern on `df55be21`. The 5:50 PM
fallback runs only if the first wave supplies no timely auditable pass or
trade. The baseline observer receipts remain in place. Consolidated
[Full validation](https://github.com/dock108dev/predict/actions/runs/47268247296)
and [CodeQL](https://github.com/dock108dev/predict/actions/runs/47268247542)
passed on the exact integrated revision. Full readiness accepted all required
reports. Offline passed 4,468 cases with nine recorded skips. PostgreSQL 16
passed 784 cases across four shards with one documented retained-population
skip. Chromium passed 157 portable and 42 PostgreSQL-backed cases. Eight
documented WebKit-only cases skipped in the portable Chromium lane. The two
Dashboard win-target cases, the first-decision frame, and the exact
Dashboard/Follow delivery test all passed in the SQL-backed browser lane.
Source lint and format, workflow and secret checks, dependency audits,
documentation, package smoke, and disposable Compose also passed. Retained
reports are in `.local/predict-audit-remediation-20261203/hosted-full-isolation/47268247296/`.

The signed-in 390 px Dashboard and Follow watch covered the ordinary 11:50 PM
Eastern Monitor slot on the exact installed revision. One physical
San Antonio–Dallas confirmation affected four exact offers. Three Dashboard
reference acknowledgments appeared in 8.018 s and the watched Follow in
7.951 s. The fourth, a Novig moneyline, reached SQL at 10.179 s and has no
matching confirmation frame in the receipt. The join records that as a
confirmation miss. The slot finished with 31 events and yielded zero eligible
material reprices or withdrawals for the scoped offers. Reported material p95
therefore stays open under the existing target. The watch made 522 passive
HTTP 200 reads with zero provider requests or scheduled calculations and closed
after the slot and its existing drain. The joined receipt is in
`.local/cleanup-audit-paper-20261203/dashboard-final.614uR9/monitor-pilot/`.

Installed Data returned 401 before sign-in and 200 after sign-in. Chromium
opened More filters and exposed Calculation. Caddy returned 403 for the
foreign Origin. Signed-in Settings and its ordinary controls status returned
HTTP 200 and reported the preserved Stop and pause state. These receipts are
under `.local/cleanup-audit-20261203/`.

## Previous assignment: restore the official-liquidity experiment and finish live reliability

The installed baseline is `c10207f471cb68ffcba0c04553ac72fec2c3258b`.
[Guarded CI](https://github.com/dock108dev/predict/actions/runs/47022506086)
deployed it on December 2 at 9:53 PM Eastern. The signed-in watch ended at
10:35 PM with healthy roles and an empty exact publication queue. Both
10:20 PM protected captures missed on the installed revision because the
separate original-response archive was at its 16,384-entry cap. The audit
release preserves ordinary admission through archive damage. Protected raw
retention, official-depth freeze, and their end-to-end campaign evidence
remain open.

Restore bounded protected receipt capacity and sufficient operating headroom.
Preserve original bytes and gap history, the campaign, and existing controls
and accounting. Fix the official-depth stream-gap path so missing validity
evidence becomes a coverage gap. Verify a naturally due T−10 original,
timely commit by the recorded deadline, exact official depth, and the dated
campaign result. The next known scheduled checkpoint when scoped was December
3 at 5:50 PM Eastern. Recheck the scheduler before using that window.

Use December 1 Eastern as the active reporting start. The active campaign
already covers December 1–2. Only the December 1 10:50 AM Southern Indiana at
West Georgia checkpoint passes the installed official retained-replay anchor.
The two-date read-only NCAAB raw recovery preview recovered zero additional
checkpoints. Preserve missing, refused, cancelled, partial, and valid zero
states. All 20 existing graded trades depend on November 29–30 evidence.
Keep that evidence in the campaign history. An older-data purge is contingent
on a demonstrated storage need, a dependency-aware export and restore
rehearsal, and an approved deletion scope before December 1 Eastern.

In the same assignment, finish the default Dashboard refresh under a slate
exceeding the 512-head focused read limit, exact material publication latency,
and the native Data display of saved sportsbook and fair prices when EV is
unavailable. Preserve scope reconciliation, exact pins, withdrawals, and dated
evidence. Diagnose ordinary comparison worker exits using their actual exit
and failure evidence. The Kings–Suns natural reprice took about 224 seconds
to reach the Dashboard and Follow, with about 205 seconds waiting for
publication selection. Use the live eligibility and timing rule below to
assess the ten-second target. Retained production witnesses are in
`.local/predict-evening-20261202/` and `.local/predict-monitor-20261202/product/`.

### December 2 qualification and release

Local `main`, upstream and the three healthy installed roles were all
`c10207f471cb68ffcba0c04553ac72fec2c3258b` at the start. The nearest eligible
natural capture was still December 3 at 5:50–5:51 PM Eastern, for Princeton at
Vermont and Western Illinois at Indiana. At 10:57 PM Eastern the host had
1,850,236,928 bytes free, PostgreSQL used 3,727,752,215 bytes against its
4 GiB cap, and research had 157,954,593 unreserved bytes. The ordinary archive
had 16,384 manifest entries and 98,332,749 compressed payload bytes. The
next two games each carry a 5 MiB SQL research reservation. Those independent
checks leave runway for the guarded release and the next normal wave.

Disposable PostgreSQL verified two checkpoint members sharing one newly
protected original and settling two objects once, with the ordinary manifest
full. It also verified zero dispatch on a capacity refusal or claim revocation
during the capacity check, and a separately diagnosed corrupt paid original.
The protected manifest and payloads have their own 4,096-entry and 256 MiB
limits. The collector checks a full allowed response plus disk runway before
dispatch, and the exact-time recovery reader checks both manifests. Mixed
official-depth evidence kept Kalshi eligible beside a Polymarket US stream
gap with no prior validity.

The installed read-only replay preview confirmed the December 1 denominator
of 73 games, with two sportsbook captures, 65 misses, five refusals, and one
cancellation. Southern Indiana at West Georgia had qualifying official depth
and zero selected tickets. Champion Christian at Southern had sportsbook
evidence only. December 2 had 79 misses and one refusal across 80 games.
The original-body recovery preview found zero additional qualifying games.
Historical November 29–30 tickets remain available through history and exact
exports.

The Kings–Suns receipt took 12.47 seconds to reach SQL and 204.87 seconds
more to select for publication. In the matching 1,099-older/396-new durable
work replay the target moved from selection turn 23 to turn one, in position
25, alongside the oldest 24. The signed-in 390 px fixture reproduced the old
unscoped 503 on 514 heads, then verified scoped page ordering, a reprice, a
withdrawal and a restored arrival with simultaneous Follow reads. Fixture
reprice frames took 294.8 ms on Dashboard and 261.1 ms on Follow. Withdrawal
frames took 139.7 ms and 114.1 ms. The ten-second objective uses installed
natural receipts and is measured separately from the fixture.

The requested live qualification follows the next eligible normal T−10
slot through settled accounting, verified original bytes, a by-deadline
checkpoint commit, official depth, and the dated campaign result. Ordinary
pricing must also publish around that slot. The existing latency objective
uses independent material receipts and individual witnesses when traffic is
sparse. The observation ends when the requested capture and surrounding
ordinary pricing have their evidence.

After the installed journeys and ordinary pricing checks passed, the
overnight read-only polling ended. Resume observation shortly before the
scheduled window, after rechecking the schedule and installed controls.

Installed child wait statuses at 10:50 PM Eastern showed the collector's
SIGUSR2 and SIGUSR1 deliveries killing ordinary comparison children during
their exit. The ordinary child now ignores late pause/resume signals after
closing the SQL turn. The supervisor retains the real exit status and
bounded sanitized frames. A disposable PostgreSQL check observed the last
good generation through an injected child exit and a subsequent complete
generation committed by the same owner loop.

The integrated candidate is `c2510b1510facf99601957a573a7af73bb44c189`
on local and upstream `main`. The selected local checks passed 609
portable, 170 PostgreSQL, and 44 browser tests, plus 47 subtests. Ruff,
workflow lint, secret scanning, and 61 maintained documents passed.
The first [guarded release](https://github.com/dock108dev/predict/actions/runs/47032338319)
passed checks and published all three pinned images. Its bounded SSH
handoff expired after web and collector became healthy and archive was
created. The [guarded recovery](https://github.com/dock108dev/predict/actions/runs/47033094721)
uses the same SHA and published images with the recovery protocol's longer
handoff allowance. It completed at 11:13 PM Eastern and verified the pinned
web, collector and archive images, each reporting that SHA. CodeQL also
passed. The collector began the restored prospective interval at
11:08:29 PM Eastern, its durable runtime start on the capture repair.
The campaign's original prospective cutoff remains part of its saved
history. PostgreSQL stayed on schema 134. At 11:14 PM, comparison
generation 53184 was complete with 40 of 40 components and zero pending.
Native odds committed at 11:13:58 PM. Dispatch was enabled with no Stop or
source pauses, and the next eligible protected slot remained December 3
at 5:50 PM Eastern.

Installed sign-in verified the active December 1–2 coverage and the exact
bytes of all 20 historical trade rows and both November run exports. The
old trade bookmark reopened its exact inspector and downloaded full trade
history. The December 1 replay published as `5ef408ef` with one valid zero
from 73 tracked games. December 2's `b0d090ed` had no usable depth across
80 tracked games. The installed Data assets render the archived HCU–Louisiana
export as Caesars −170 and fair −145 with unavailable EV and sizing.
That original live Data revision aged out of the native snapshot table.
A separate retained NIU–Green Bay Data journey returned HTTP 200 with
Novig +115, FanDuel −105, fair +104, and matching exact export bytes.

The live Dashboard
loaded 5,392 stored heads with successful scoped refresh and simultaneous
Follow. Two competing Dashboard tabs exposed transient scoped 503 replies
that still initiated repeated full reads. The predecessor watch reached
5,554 stored heads with 230 scoped 503s and 35 full reads on the primary
tab. Follow returned 309 successful reads through its own lane. The
disposable 514-head regression then held the real focused lane. The
repaired client kept its prior exact row and retried its scope through
two busy replies with no full read. Follow showed the new revision before
the Dashboard recovered to it.

[Guarded web release](https://github.com/dock108dev/predict/actions/runs/47034384766)
installed `bf448fccaa72f40ad76f1669e20dd906610ffcb5` at 11:22:42 PM
Eastern. The workflow reused the `c2510b15` collector and archive. All
three exact image digests and the installed Dashboard, Data and
Experiment asset hashes matched at 11:23:35 PM. Ordinary generation
53230 was ready with 40 of 40 components at 11:23:32 PM, and six distinct
material receipt groups completed within the last three minutes. Those
SQL groups are separate from foreground latency witnesses. The next
natural protected target remained December 3 at 5:50 PM Eastern.
Release and capture readiness evidence is in
`.local/predict-reliability-20261202/`.

At 11:24 PM Eastern, the signed-in 390 px Dashboard loaded 5,564 stored
heads. It received 13 consecutive focused busy replies and recovered to
a scoped 200 with zero full-board requests during the burst. Scoped
responses overlapped successful Follow reads. The observation reached
5,628 heads, with 60 successful scoped replies, 94 busy scoped replies,
eight full reads including startup and periodic reads, and 153 successful
Follow replies. The repaired pair recorded zero passive provider requests
and scheduled calculations.

Sixteen ordinary sportsbook pages committed in the repaired observation,
including nine Monitor pages. One Eastern Washington–Portland State
material receipt reached SQL in 5.541 seconds, selected 0.247 seconds
later and committed ten exact offers another 0.729 seconds later.
The total was 6.517 seconds to the offer commit. The foreground exact
shortlist had zero eligible material receipts, so this witness ends at
SQL. The live ten-second target remains an open measurement. Exact work
was empty at the end of the ordinary observation.

## December 2 cleanup audit remediation

The audited baseline was `b0b923e05009602c1760332d2694250e6d7913bb` on local
`main` and its tracking ref. [Guarded release attempt 2](https://github.com/dock108dev/predict/actions/runs/47002455514/attempts/2)
deployed that baseline after reusing its successful candidate checks.

The local work settles valid paid responses through original archive damage,
checks Monitor scope before fact admission, and records diagnostics and receipt
index problems independently of committed facts. Data retains available evidence
through archive damage. Settings keeps acknowledged controls through older
status replies. Candidate preflight checks executed evidence in the selected
lanes, and historical replays have explicit prerequisites. The ordinary Dashboard
reads committed native offers and values them through shared exact valuation
rules. [December 2 redesign evidence](archive.md#december-2-dashboard-and-experiments-redesign)
records the completed design and its independent verification.

The locally integrated changes are in the single `main` working copy. The
combined preflight passed 560 portable, 141 PostgreSQL and 85 browser tests.
The final routing additions also passed the focused collector and 20 cohort
tests. The 390 px fixture reached the exact reprice and withdrawal on both
Dashboard and Follow. The read-only snapshot reopened the pinned Experiment
export with all 15 retained records and nine saved fingerprints matching.

The [guarded release](https://github.com/dock108dev/predict/actions/runs/47022506086)
installed `c10207f471cb68ffcba0c04553ac72fec2c3258b` on the healthy web,
collector, and archive. [CodeQL](https://github.com/dock108dev/predict/actions/runs/47022505669)
completed successfully. The live delivery objective continues on the deployed
revision.

## Active assignment: deliver 95% of eligible Dashboard updates within ten seconds

The lead owns the next signed-in observation once the candidate is deployed and
ordinary collection produces eligible material receipts. Join each usable SGO
receipt to the correct exact offer's first visible frame at 390 px. Report
Follow separately and use independent receipts to assess the existing 95%
within ten seconds objective. If ordinary traffic leaves a gap, retain the
individual observations and which cases remain unobserved.

The earlier delivery work started on `e2a3162e6728b3f760b136b49ebb87a53a1266c7`
with a successful [guarded baseline](https://github.com/dock108dev/predict/actions/runs/46920202588/attempts/2).

The retained Toledo–Ohio material reprice was 55th of 76 queued offers. Five sampled storage-busy attempts and two committed batches preceded selection of the exact offer. Its receipt-to-SQL commit was 5.072 seconds, SQL commit to successful selection was 16.784 seconds and selection to offer commit was 1.886 seconds. Its Dashboard frame landed at 25.600 seconds. The Jackson State–Memphis full-alternate reprice was 81st of 226, with two sampled storage-busy attempts, a publication-lock timeout and three committed batches ahead. SQL commit to the successful selection was 22.601 seconds. These observations locate time in writer access and batch position. Retained once-per-second status samples can omit attempts, so the matched replay records each attempt and its outcome.

The reference worker now queues for storage for a bounded material turn, then checks the saved runtime authority and protected checkpoint again before valuation. It keeps material batches at up to 48 exact offers and dispatches confirmations in their own existing 24-offer batches. The matched withdrawal replay exposed a second collision: a routine native writer took publication about four milliseconds ahead of the ready material batch. The after-commit handoff lets an eligible material batch claim the publication lock first. With no eligible work or when the handoff expires, routine writes proceed. The receipt and its valuation still commit under the same transactional authority and physical storage guards.

| Shape-matched PostgreSQL case | Receipt to admission, before / after | Admission to selection, before / after | Selection to offer commit, before / after | Receipt to offer commit, before / after |
| --- | ---: | ---: | ---: | ---: |
| Toledo reprice | 1.876 / 1.843 s | 18.159 / 2.044 s | 0.842 / 0.786 s | 20.877 / 4.673 s |
| Toledo withdrawal | 1.828 / 1.812 s | 18.380 / 3.784 s | 0.840 / 0.785 s | 21.048 / 6.382 s |
| Jackson reprice | 1.809 / 1.806 s | 20.708 / 2.045 s | 1.873 / 1.699 s | 24.390 / 5.551 s |
| Jackson withdrawal | 3.387 / 1.830 s | 26.357 / 0.008 s | 1.886 / 1.693 s | 31.630 / 3.531 s |

Both replays used scheduled Monitor dispatch against disposable PostgreSQL with four-second arrival cadence, two-second routine writes and identical labeled transaction load. Both settled ten measured pages and two setup pages with 23 charged objects and zero holds. Exact final revision `ae47af3e1c9bb7c896e1c8311dc666b1b5ae0275` also committed 14 and 13 routine native writes and drained all 76 and 226 queued heads, including confirmations. The Toledo withdrawal kept its pending age and original material receipt through a later confirmation, removed live EV, and retained its dated calculation. These timings end at the offer commit.

The enqueue plan now reads signed lines once for native offers matched to events on the page. At representative fan-out it produced identical queue witnesses and reduced median disposable SQL time from 7.12 to 2.60 ms at 72 affected offers, and from 148.29 to 16.44 ms at 226. On the installed database a read-only probe against 226 active matching offers reached the three-second limit with the original join and finished in 116 ms with the indexed join. This probe measures dependency selection and grouping. The matched replay separately exercises the durable upsert and notification.

The [guarded release](https://github.com/dock108dev/predict/actions/runs/46932495617) installed `772b6339312079b43992764d9d9a25e367899aca` on the healthy web, collector and archive. Selected hosted checks passed 341 portable and 87 PostgreSQL tests. Local PostgreSQL and browser qualification passed 27 tests and three subtests, including pending-work restart, an older racing response, T−10 recovery, and the signed-in 390 px Dashboard and Follow reprice and withdrawal. The 15-record pinned Experiment export matched with zero provider requests. The foreground watch began at 12:17 ET with preselected exact offers and an ordinary one-tab/two-tab rotation.

The 12:23:52 ET Stony Brook scheduled confirmation exposed a separate focused-read delay. It took 4.074 seconds to admit, 4.916 seconds to select and 0.766 seconds to publish. The focused request already underway read a pre-commit snapshot. Its confirmed venue-book summary took 1.498 seconds, and the next exact request spent another 1.585 seconds on the same summary. Dashboard painted at 13.454 seconds and Follow at 10.107 seconds. Its 231.401-second schedule wait and 0.574-second HTTP fetch preceded receipt. The watch records unchanged confirmations separately from material receipts.

Migration 134 maintains compact book facts with each offer and preserves current lifecycle, reschedule and runtime authority checks in the focused reader. It still uses the original depth for unfamiliar wire values. At 12,320 offers with 3,334 in scope, median summary time went from 157 to 7.5 ms with identical per-venue counts and expiries. Backfill took 2.4 seconds and used 4.8 MB. In the same Monitor workload it added up to 41 ms to a successful exact publication batch. Local qualification passed 74 SQL and browser tests plus seven subtests, and the final schema-and-browser selection passed 22 tests plus three subtests.

The [first maintenance attempt](https://github.com/dock108dev/predict/actions/runs/46933687700) committed schema 134 and retained its 1,802,887,912-byte pre-migration backup, then the collector's existing 1 GiB startup floor refused the remaining 186 MiB. An earlier complete dump, `before-migration.zBqFzeD0.dump`, was moved from the host to the owner's private `.local/host-backup-relocation-20261202/` directory. Size, SHA-256 and the PostgreSQL restore catalog were checked before the redundant server copy was removed. The current pre-migration backup stayed on the server. Free space returned to 1,942,159,360 bytes. The [guarded recovery](https://github.com/dock108dev/predict/actions/runs/46934335904) installed `00542063de6c2c4f1ed72025989597d8e2107c77` on all three healthy roles by 12:46:37 ET. Hosted checks passed 440 portable, 91 PostgreSQL and 31 browser tests. The pinned 15-record Experiment export matched again.

On the same live Stony Brook one-tab scope, the median focused venue-book summary dropped from 1.492 seconds on `772b633` to 0.157 seconds after the compact projection. At 12:54:04 ET an ordinary Monitor receipt replaced both BetMGM inputs to the exact Stony Brook spread. It admitted in 4.155 seconds. Dashboard removed live EV and retained 53¢ (−113) and dated −3.62% at 5.560 seconds. Follow reached the same terminal state at 4.477 seconds. Those reads used snapshots after SQL admission and proved the authoritative withdrawal of both inputs to the previously visible revision. The later valuation revision painted at 10.760 seconds and 9.737 seconds. The schedule wait was 242.622 seconds and HTTP was 1.783 seconds. The successful material batch picked the exact offer eighth of 26 and reached its commit 5.233 seconds after admission. The largest post-commit interval was 3.089 seconds before its selection started.

A separate controlled race reproduced one mechanism for waiting before selection. A startup fee sweep had already read 22 routine books when the next Monitor page committed material work. The old sweep waited on the handoff meant for the same reference loop eight times, then first reflected the offer 2.342 seconds after admission. The sweep now yields immediately, keeps the unfinished books pending, and lets the loop select exact work. In the same replay, exact selection began 0.137 seconds after commit and the correct offer and its acknowledgment committed together at 0.198 seconds. This reproduces the self-wait. The retained Stony trace records the pre-selection gap without identifying what the reference loop was doing during it.

The [final guarded release](https://github.com/dock108dev/predict/actions/runs/46935411229) installed `ae47af3e1c9bb7c896e1c8311dc666b1b5ae0275` on the healthy web, collector and archive by 13:06:13 ET. It passed 440 portable, 91 PostgreSQL and 31 browser tests in hosted validation. Local final tests included stale response ordering, durable restart, T−10 recovery, and 390 px first frames in a disposable browser path. That browser measured 139.9 ms for a reprice and 109.3 ms for a withdrawal on both Dashboard and Follow, with no provider calls from passive reads. The installed pinned 15-record Experiment export matched, with no provider requests.

The final foreground watch ran 13:06–13:25 ET with a one-tab Stony Brook scope outside Monitor and a two-tab Knicks–Bucks scope across the ordinary 13:20 Monitor slot. It observed 49 physical page clocks, 17 from Monitor, and 47 SQL commits. Receipt to admission had a 2.228-second median, 4.296-second p95 and 5.276-second maximum across these SQL writes. All 51 paid attempts resolved, with 112 charged objects matching 112 accounted and zero per-attempt discrepancies. The 2,072 passive browser replies recorded zero provider requests and zero scheduled calculations. Dispatch remained enabled with no Stop or source pauses. The Monitor continued after the observer closed.

The final build's one eligible material receipt was the 13:20:43 ET Knicks–Bucks BetMGM moneyline reprice from +225 to +220. The exact Polymarket US offer remained 71¢ (−245), and live EV moved from −0.78% to −1.24%. Dashboard painted the correction at 8.095 seconds and Follow at 6.811 seconds. Schedule wait was 43.524 seconds and HTTP was 0.199 seconds. The receipt admitted in 2.728 seconds, selected 0.087 seconds later in position 15 of the first 48-head material batch, and published in 3.669 seconds. That batch waited 2.710 seconds for the publication lock and took 0.820 seconds for valuation and commit. Dashboard delivery added 1.611 seconds. The first correct material frame passed the deadline. The watch recorded zero deadline misses, authoritative receipt supersessions and protected material receipts. The planned one-tab typical, one-tab busy and two-tab typical material cells remain empty. One material receipt in 18.5 minutes of active foreground scope leaves the live 10-second p95 unverified. The preceding revision supplied the timed natural Stony Brook withdrawal. The final revision's natural withdrawal remains unwitnessed and its controlled withdrawal passed.

## Previous assignment: commit ordinary Monitor receipts within three seconds

December 2 starts on `93a76aef24081b638b75989131f8637d24a663b6`, confirmed on local `main`, upstream and all three healthy installed roles. The [guarded baseline](https://github.com/dock108dev/predict/actions/runs/46829926485) passed. Measure physical pages by receipt digest and response time. SQL admission ends at successful commit. Monitor pickup, HTTP, exact offer publication, and the first visible Dashboard and Follow frames have separate clocks.

The installed collector retried the shared storage lock 16 times for receipt `4c110c9a` and 11 times for `03fac85e`. Their receipt-to-pre-commit measurements were 16.65 and 9.93 seconds. Live PostgreSQL sampling caught successive native Dashboard writers holding that lock for at least 1.24 and 1.69 seconds. A research writer held the current-row lock while it waited for storage. Optional native writers now yield between transactions while a settled Monitor page admits. The page retains its turn across its existing retries and releases it on SQL commit, before Monitor cohort projection. An already fetched native batch can resume with its original data and must recheck protected checkpoint priority.

The disposable replay uses the normal Activity Monitor dispatch and worker, a full 16,384-entry archive, and 12 physical receipts matching the slow NCAAB shape. Each page has two event frames, 48 normalized odds rows, 116 reference rows, and 22 affected native offers. Native writes run every two seconds. With 1.8 seconds of labeled work inside each of the first two real native transactions, the slow confirmation improved from 3.944 to 1.842 seconds receipt to commit. Retries fell from eight to five and backoff from 3.617 to 1.509 seconds. The second routine native writer yielded and the first finished its transaction. Receipt-to-commit medians were 0.249 and 0.254 seconds. A second candidate run committed the slow case in 2.413 seconds and verified all 22 exact publications. A 29,598-byte retained page with rebased timestamps committed in 201 ms. The replay exercises unchanged confirmation, price change, withdrawal, and restoration. The 390 px browser fixture observed exact price and withdrawal frames in 130 and 108 ms, with zero provider requests on passive reads.

The [guarded release](https://github.com/dock108dev/predict/actions/runs/46920202588/attempts/2) installed `e2a3162e6728b3f760b136b49ebb87a53a1266c7` on the healthy web, collector and archive. The first attempt reached the SSH handoff time limit after publishing the images and updating two roles. The guarded rerun reused the images and finished in 54.1 seconds. Hosted validation passed 478 portable and 88 PostgreSQL tests. Local 390 px browser and scanner commit checks passed six tests. The tracker continues in the working copy with the earlier delivery entries preserved.

Two exact natural price changes reached the signed-in 390 px Dashboard and Follow, both on scheduled event refreshes outside the Monitor slot. Toledo–Ohio admitted Caesars +122/−145 to +118/−140 in 5.072 seconds and waited another 18.669 seconds for the exact offer commit. Dashboard displayed the resulting revision at 25.600 seconds and Follow at 25.481 seconds. Jackson State–Memphis was a single-event full-alternate response. It admitted in 11.089 seconds, including 7.937 seconds of SQL execution for 857 reference rows and 226 affected offers. The exact offer committed another 25.764 seconds later, and its EV changed from +3.19% to +1.85% at 43.255 seconds on Dashboard and 37.567 seconds on Follow. Neither witness was in sampled T−10 protection. Toledo encountered five storage-busy deferrals before its third batch. Jackson encountered two storage-busy deferrals and one publication-lock timeout before its fourth batch. The pinned 15-record frozen Experiment export matched.

The 11:20 ET Monitor started 0.430 seconds after its slot. Its 10-minute observation included 15 independent receipts and 13 actual SQL commits. Two paid pages were empty. Commit timings were 5.162, 6.350, 4.041, 4.079, 7.512, 5.896, 7.809, 4.016, 3.294, 7.709, 4.700, 3.019 and 5.012 seconds. The median was 5.012 seconds. All observed nonempty Monitor admissions exceeded the three-second budget. The 13-page sample supports individual timings, and the 56 admitted receipts across all SGO traffic had a 4.915-second median, 9.033-second empirical p95 and 13.667-second maximum. The maximum came from a full-alternate refresh. The earlier `93a76aef` baseline had 24 Monitor pre-commit clocks at 2.470 seconds median, 10.087 seconds p95 and 16.653 seconds maximum. Eight fresh baseline read-only SQL upper bounds had a 6.839-second median and 11.838-second maximum. The before/after replay establishes the controlled gain with comparable commit clocks.

Monitor SQL execution took 3.965 seconds median, with 38 ms median advisory wait and 3.8 ms median COMMIT. Post-commit cohort projection held the page worker for 4.650 seconds median and 8.081 seconds worst. Commit-to-page finish was 8.069 seconds median and 12.950 seconds worst. The next Monitor pickup followed the previous page finish by 31.672 seconds median, including interleaved work. Pickup-to-HTTP start was 3.949 seconds median and HTTP was 0.262 seconds median. T−10 held the earlier 10:50 baseline run for about 76.5 seconds before dispatch. The installed candidate window had zero sampled protection overlap. All 58 paid attempts settled with 151 charged objects matching the breakdowns.

The ordinary-slot Jackson–Memphis line replacement admitted in 7.809 seconds and spent another 9.099 seconds reaching the exact offer commit. The two first visible frames arrived at 21.211 seconds on Dashboard and 25.015 seconds on Follow, preserving the posted +130 and +4.19% EV. Across five independent exact phone witnesses, Dashboard arrived at 30.322 seconds median and 43.255 seconds worst, with Follow at 30.194 and 37.947 seconds. The sample showed zero missed exact frames or material supersessions. An explicit live withdrawal remains unwitnessed. The controlled browser replay verifies a priced offer losing live EV and preserving dated evidence on withdrawal. The phone sessions recorded 3,400 passive read replies, including 861 Follow busy replies, and zero provider requests or scheduled calculations. At the installed cutoff the Monitor continued normally. The prior publication backlog reached 98.224 seconds and cleared, and the final two pending offers were fresh. Across the ordinary Monitor receipts, the first successful exact batch selected at 1.003 seconds median after admission commit, and the final sampled acknowledgment was at 17.535 seconds median before its publication commit.

The next admission improvement is to shorten `native_trading_sgo_work.enqueue` inside the committed receipt transaction. Receipt `71b6a874` affected 72 offers, used 2.978 seconds in enqueue, and committed in 7.512 seconds with zero retries. Compare the same ordinary page and native load with an SQL plan for the dependency join and queue upsert, keeping exact receipt identity and the transactional wake. The two larger phone traces locate their additional delay between SQL commit and the successful exact valuation batch.

## Previous assignment: deliver accepted SportsGameOdds changes to the exact Dashboard offer

The December 2 start point is `4b43e442384603ac071da6dfc79348d5c1c60817` on local and upstream `main`. The web, collector and archive all report that revision and healthy status. Both jobs in the [baseline guarded release](https://github.com/dock108dev/predict/actions/runs/46819449470) succeeded. The retained Knicks–Bucks Caesars −110 confirmation took 2.7 seconds from receipt to SQL admission and about 8 minutes 20 seconds from admission to the stored offer. It kept the original provider timestamp. This assignment measures changed odds and withdrawals.

Follow one receipt through admission, exact-offer scheduling, shared-writer deferral, valuation commit and first visible frame in a signed-in 390 px Dashboard and open Follow. The owner’s target is typically 3–5 seconds and 10 seconds at p95 from receipt to visible. Record the scheduled wait and HTTP separately. Use the same busy disposable PostgreSQL replay before and after, including an older racing response, restart and protected-period recovery. Run the selected guarded release checks on the final candidate. Observe ordinary installed collection until a changed price and a withdrawal are witnessed or ordinary traffic or acquisition availability leaves one unavailable. Report individual observations when the sample cannot support p95.

Keep unchanged-line confirmation, exact matching, dated withdrawal evidence, Stop/Pause, provider budget, T−10 priority and frozen Experiment replay. Broader board, native venue delivery and Experiment storage work remain in their existing assignments.

### Delivery audit

The old worker inferred updates from a per-league admission clock and queued observed native offers for affected events. A later selection went ahead of work already waiting. During the installed baseline probe the backlog ranged from 6,329 to 6,525 offers. The shared storage admission guard reported busy in 15 of 30 one-second samples. In the controlled replay, four unchanged pages each selected 24 offers ahead of a waiting target. The successful writer took 11 ms for the changed price and 24 ms for the withdrawal, including lock and guard checks. The same replay at the same two-second turn cadence reduced admission-to-commit from 10.55 to 2.17 seconds for the price change and from 10.69 to 2.17 seconds for the withdrawal. The changed and withdrawn pages each scheduled one exact dependent offer, which went on the first available turn.

The committed SGO page now enqueues the exact event, family and canonical line partition. PostgreSQL wakes the reference worker after commit. Pending offers retain their first queue time as more receipts arrive, and a material revision keeps its own receipt through a later confirmation. The valuation reads the latest admitted native image under the existing locks and acknowledges the work in the same transaction as the offer. Dashboard and Follow continue reading that committed state. The signed-in 390 px fixture measured 128 ms from receipt to frame for a changed price and 114 ms for a withdrawal, using real ingress, notification, worker, and browser. The withdrawal removed live EV and kept the dated evidence. The PostgreSQL replay also exercised the older-response race, restart with work pending and a protected checkpoint followed by recovery.

A separate disposable 8,000-head probe measured 57 ms to publish and commit 24 affected heads, versus 46 ms on the small fixture. The indexed selector returned the exact material head first even with nearly 8,000 queued rows. This verifies the operation at that row count with synthetic peer rows. The production load and tail still require actual traffic or a concurrent workload replay.

The [guarded schema release](https://github.com/dock108dev/predict/actions/runs/46826158375) installed `e5fa048a` and migration 133. The ordinary sample captured 632 completed material offer updates across 43 receipts, with zero sampled work left incomplete and zero overwritten material witnesses. The oldest sampled pending work, including confirmations, reached 9.44 seconds. The largest sampled receipt-to-admission was 5.79 seconds. The natural sample had no protected interval. The protected replay separately verified recovery at the newest revision, a racing older response and retained Stop/Pause authority. The 15-record pinned Experiment export matched.

| Installed observation | Receipt to admission | Admission to commit | Commit to Dashboard / Follow |
| --- | ---: | ---: | ---: |
| Hornets–Celtics line restored, same displayed EV | 1.36 s | 3.42 s | 0.93 s / 0.57 s |
| Vanderbilt–Notre Dame check, same prices and EV | 1.59 s | 4.75 s | 0.55 s / 0.42 s |
| Vanderbilt–Notre Dame BetMGM price change | 2.32 s | 2.11 s | Exact state inspected after publication |
| Denver–Philadelphia total withdrawal | 4.32 s | 1.80 s | Exact state inspected after publication |

The live foreground cases were 5.71 seconds Dashboard and 5.34 seconds Follow for Hornets–Celtics, and 6.88 and 6.76 seconds for Vanderbilt–Notre Dame. The follow-up inspection of the Denver withdrawal preserved the +6.38% dated calculation while live EV was unavailable. Its preceding head had already lost live EV. The foreground fixture proves a priced offer losing live EV after an exact withdrawal. Passive reads scheduled zero provider requests. The sample has no receipt-to-first-frame p95 for live material repricing and withdrawal.

The capped original-response archive held 16,384 entries and 15,252 compressed files. Its full file scan alone took 163 ms. The receipt-cap check now runs before compression or the directory scan, preserving the same gap and field census. The [final guarded release](https://github.com/dock108dev/predict/actions/runs/46829926485) installed `93a76aef` on the healthy web, collector and archive. Ordinary SGO admission resumed with the retained `receipt_count_cap` gap, an empty pending queue at the check, and the same budget and controls. The final signed-in 390 px Dashboard and Follow showed the identical Vanderbilt offer revision at 71¢ (−245) and −3.94% EV, with zero passive requests to the provider. The pinned Experiment export matched again. Broader release checks passed 876 portable, 199 PostgreSQL and 47 browser tests.

### Post-audit verification plan

1. Keep a trace keyed by receipt, accepted quote revision, exact offer, and valuation snapshot. Capture deadline or Monitor slot, HTTP duration, ingress phases, first queue time, selected time, deferred time by reason, valuation commit and first in-viewport frame on Dashboard and Follow. Report provider schedule and transport separately from the 3–5 second typical and 10 second p95 receipt-to-visible target.
2. Reuse the controlled price change and withdrawal with the same inputs and cadence for each candidate. Scale the workload probe by replaying admitted SGO pages and native writes concurrently at normal observed rates across the six-league slate. Include stable and newer inputs, a stale response racing a newer one, restart with pending work, saved Pause, T−10 and recovery. Confirm the returned exact and dated values and zero passive provider requests. Track changed, withdrawn, superseded and pending separately, including the oldest live pending age.
3. During ordinary installed collection join the real receipt to the exact read and frame. Keep raw individual observations and do not use multiple offers from the same page as independent p95 observations. Report protection separately and include it in the all-traffic result. Stop each installed witness once its evidence is joined, or record the missing event and the fixture that covers it when the eligible ordinary window passes.
4. Measure and reduce the receipt-to-admission tail on ordinary Monitor pages. The slowest observed page took 5.79 seconds before the admission clock and another 3.29 seconds to commit its offer. Split the first stage into receipt retention, parsing, preparation, ingress wait and SQL lock/run time for the same replayed page. Compare its receipt-to-admission timing against the 5.79-second witness and verify that the first visible frame, T−10 priority and frozen export still reconcile.

## Previous assignment: keep exact Dashboard market state until source evidence changes it

The running web, collector, and archive all report `8753fec44a0da66d30d26c14d61d5cb6ecece8a9`, matching the local and upstream `main` baseline and the [successful guarded deployment](https://github.com/dock108dev/predict/actions/runs/46805681164). Preserve its committed exact-offer and venue-card reconciliation.

- **SportsGameOdds ingestion and refresh** owns exact availability, same-line confirmation, observation ordering, and reference eligibility. The provider change time and accepted check time remain separate. A failed, incomplete, or differently scoped refresh preserves previously accepted members absent explicit authority.
- **Native books and continuity** owns transport admission, ordered book changes, authoritative empty and closed states, and continuity loss and recovery. A known stream interruption keeps the last odds and evidence readable and requires execution recheck until qualified recovery.
- **Dashboard read and browser** owns full and focused reads, same-snapshot cards and offers, Ranked EV, Upcoming, New +EV, and Follow. A quote stays visible across routine refreshes. Same-price confirmation updates its evidence clock while preserving ordering and arrivals.
- **Lead integration and release** owns the cross-slice tests, protected cutoff and frozen export comparison, exact-revision preflight and guarded deployment, and installed provider-to-database-to-browser traces.

The shared contract uses the existing current rows, source evidence, and publication path. Dashboard eligibility follows authoritative changes and pregame lifecycle. Refresh clocks measure lag and schedule collection. Experiment capture and replay keep their cutoff-specific policies. Stop, Pause, quota, reservation, and hold records remain operational constraints.

The owner acceptance calls for deterministic, disposable PostgreSQL, and signed-in desktop and 390 px browser checks. The repository's selected exact-revision checks govern deployment. Installed observation needs a scheduled SGO line across two polls and a native book through a quiet interval and a subsequent material change, with focused-read and receipt-to-visible timings. Stop sampling each path once its exact evidence is joined. If normal traffic or access prevents a witness, retain the missing observation, the reason, and its fixture coverage.

The installed baseline's UMBC Novig Follow showed +160, +1.50% EV and $533.63 at the posted odds, then changed to “Book expired” on its original local deadline. An independent signed-in 390 px read confirmed the separate priority-read contention response, “Live offer reads are busy.” The release comparison records focused timing and busy replies separately. Source status reported the existing SGO original-response count cap and missing ProphetX production affiliate access. The Dashboard change uses normalized accepted evidence for any installed trace where those external records are unavailable.

The [guarded maintenance release](https://github.com/dock108dev/predict/actions/runs/46814748700) installed `a46bebe9` and migration 132. Its signed-in 390 px check found 26 focused statement cancellations. The hosted plan decoded 8,888 stored book and snapshot pairs to return 246 heads. The follow-up bounds the committed focused heads before decoding, projects book and game facts once for venue cards, and retains unfinished reference revaluation batches across shared-writer deferral. The same-snapshot comparison preserved exact offers and card counts. Installed verification compares the repaired focused route and ordinary source delivery under the existing timeouts and collection guards.

## Predict cleanup audit and live follow-through

The November 28 read-only host check found `906845aa4eae31323a20a1cfae0c124abb7739e9`
running for web, collector and archive. Migration 129 matched the packaged
ledger. The app processes still connected as the `prediction_arb` superuser.
The [guarded split-role procedure](../../hetzner.md#guarded-postgresql-role-cutover)
requires explicit owner authorization on the host. After authorized cutover,
verify each container's connection identity, a signed-in Dashboard read and
Novig reconnect, Data export, saved experiment access, and acknowledgment of a
permitted collection command. Use the existing Stop and source-pause choices.

**Win $25 · Native Liquidity · Nov 27–29** remains active. The November 28 check
found saved day runs for November 27 and 28 and November 29 scheduled. The next
known pending late capture at that inspection was November 28 at 11:50 a.m.
Eastern, with a one-minute window ending at 11:51 a.m. Source discovery can
revise the pending slate. Use the first eligible scheduled capture after the
remediation is installed to verify original receipts by T−9, settled attempts
and reservations, and one-time publication through the normal campaign replay
and saved export. Compare exact receipt IDs and clocks. Follow
[migration 129 recovery](../../hetzner.md#collector-recovery-after-the-win-25-receipt-expansion)
if a collector fallback is needed.

The guarded release selector now keeps current application and migration checks
in the plan after a fixture-only follow-up. Use [release evidence](../../CI.md)
to distinguish the actually installed revision, required selected checks and
optional Full validation. Keep the original audit evidence and sealed archives.

## Next assignment: four-venue native liquidity

The November 28 hosted check found official Dashboard books for Novig, Kalshi
and Polymarket US. Only Novig produced qualifying trades in the active Win $25
campaign. ProphetX reported that it needs a production affiliate key and
official tournament IDs, and has no protected decision capture path yet.

Carry Novig, Kalshi, Polymarket US and ProphetX through the same product flow.
Use official venue prices and depth, a shared game key and exact market/side
identity. Keep SGO sportsbook references, matching, schedule/results and audit.
Show per-venue discovery, book evidence, reference and fee status on the
Dashboard and verify committed updates and availability transitions without a page reload.
Independently prove each venue's original T−10 capture, the matching SGO T−9
commit and the saved replay of that receipt. Preserve the existing campaign and
frozen evidence, and defer the next Win $25 test. Treat missing external access
as a per-venue dependency and continue all other engineering and verification.
See [native venue collection](../../native-trading.md) and the
[guarded release procedure](../../hetzner.md).

### Release review follow-through

The guarded release installed `becb78a` and migrations 130 and 131 on November
28, 2026. The existing pilot retained its independent capture and replay path.
Novig and Polymarket US have saved native T−10 and SGO T−9 witnesses. The
signed-in Dashboard showed fresh books and original expiry for Novig, Kalshi,
and Polymarket US. The production ProphetX affiliate credential is still absent.
[Schema release](https://github.com/dock108dev/predict/actions/runs/46160154470)

The ordinary release of `94302f0b` passed its checks and stopped before host
handoff because the fast lane had insufficient time. The guarded retry installed
the same revision without additional migrations at 9:56 p.m. Eastern. Web,
collector and archive were healthy. The owner directed routine release and
retry work in this assignment to continue without another sign-off.
[Guarded retry](https://github.com/dock108dev/predict/actions/runs/46217850635)

Use the first eligible scheduled game to verify Kalshi's corrected discovery
through T−10, the matching T−9 witness and saved replay. Keep the current pilot
running and leave the next Win $25 campaign for the owner.

## Delivered: Win $10 and Kelly in the Workbench beta

Signed-in create, review, save, replay, revise and results verification passed
on production revision `8073f25`. The saved November 23–29 experiment is
running with independent Win $10 and Kelly views. November 23 is graded,
November 24 is partially graded, November 25 is collecting and November
26–29 are scheduled. Both historical sizing modes reconcile across trades,
daily and weekly totals, and exports. This release completes the Workbench
and fixed-profit implementation. Production also exercised a separate $7.50
experiment and its $7.75 revision through the same signed-in form.
[Closeout and production links](../workbench-win10-beta-closeout-20261125.md) ·
[Required release CI](https://github.com/dock108dev/predict/actions/runs/45552224802)

The [Workbench assignment](../workbench-win10-beta-20261124.md) and
[fixed-profit sizing amendment](../fixed-profit-sizing-amendment-20261124.md)
record the delivered scope, including reusable creation, scheduled replay,
shared retained inputs for the fresh 1/40 Kelly comparison, post-sizing EV
and venue selection, and daily and weekly results.

## Open operating follow-through

- **Men’s D1 slate.** The collector and Research/Data owners should reconcile
  retained schedule sources, Eastern dates, aliases, and unresolved matchups.
  November 23 and 24 have 33 and 77 provider-known eligible games respectively.
  Keep the complete expected counts unknown until independent evidence supports
  them. See the [reconciliation record](../mens-d1-reconciliation-live-windows-20261124.md).
- **Comparable T−10 capacity.** At the next naturally comparable 25-member
  production cluster, the collector owner should compare planned and persisted
  members before deadline against the physical request and credit receipts.
  The repaired collector has verified smaller live clusters. Keep the original
  25-member shortfall and its separate reconstruction evidence visible.
- **Finals and corrections.** The collector and Workbench owners should follow
  normal prior-day results and corrections into both sizing versions. The
  November 25 closeout still showed partial November 24 grades. November 29
  finals enter the November 30 5:30 a.m. Eastern run, with corrections at
  12:30 p.m. and a December 1 follow-up for unresolved games. Confirm each
  published revision against its retained result and preserve earlier grades.
  See the [scheduled collection and results jobs](https://predict.dock108.dev/settings#mens-d1-jobs).

## Delivered: unbranded Workbench presentation

Revision `b404e97` installs the unbranded Research, Data and Settings shell,
flat daily trade ledger, selected-trade inspector and retained game coverage.
The November 23–29 Kelly campaign continues on its existing definition.
The closeout records signed-in checks, pinned exports, immutable populations and
the final deployment. [Workbench closeout](../predict-first-beta-closeout-20261124.md#workbench-release) ·
[Required release CI](https://github.com/dock108dev/predict/actions/runs/45548444638)

## Delivered: first research beta with the experiment running

The [beta closeout](../predict-first-beta-closeout-20261124.md) records application
revision `825cf29`, migrations 122/123, passing required CI, signed-in production
verification and the restarted campaign's automatic grade. Local HEAD `348675f`
is a documentation follow-up. The [first-beta assignment](../predict-first-beta-20261124.md)
records the delivered issue resolution, census and provenance work. The
[November 23 audit](../nov23-data-resolution-plan-20261124.md) retains the original
findings and proposed dispositions. The installed evidence preserves seven
historical T−10 gaps and the limits on reference offers and venue inventory.

## Deployed: November 23–29 daily and weekly paper experiment

The [daily/weekly implementation and operating record](../ncaab-daily-weekly-20261124.md)
is deployed on `3743a873012ed5676b5cb35d1e59a385935207ba` with required CI
passing. The owner-facing UI created the actual men’s D1 schedule for November
23–29, using 1/40 full Kelly, 4% minimum EV, both paper portfolios and continuous
4/8/15/25% EV boundaries. Date range, sizing and EV analysis are configurable
without CLI; changes create a new immutable version. November 23/24 published
automatically, and November 25–29 are scheduled. Daily → game → trade → weekly
navigation and the exact weekly export passed on production. All 12 original
saved run hashes remain intact. November 23 selected tickets are fully graded;
November 24 results remain partial. Future operating turns and historical
full-slate/market coverage remain unproven; scheduling does not close those gaps.

## Deployed: automatic experiment results

The owner requires [automatic prior-day results and game/trade reports](../automatic-experiment-results-plan-20261124.md)
for all paper-trading experiments, rather than a one-off November 23 grading
screen. Retained score revisions should enqueue deterministic grading for every
dependent saved run; new runs should grade against already-retained results.
Version grades separately from frozen opportunity selections, and show the
day → game → trade result flow by default without a manual replay.

The shared worker and signed-in day/game/trade flow are deployed on
`3e85b6a6e9dd4a4335b8c539717ab51804a9107d`.
[Required CI](https://github.com/dock108dev/predict/actions/runs/45532782516/attempts/2)
passed after guarded backup and migration. The production worker published all
12 saved runs and the original hashes matched. The November 23 review graded
76 Best and 114 All tickets across 33 retained finals, with seven historical
missing captures visible. Back, reload, versioned exports, and the frozen trade
calculation and original receipts passed on production. The current finals
follow-through is tracked above.

## Men’s D1 reconciliation and live-window verification

The [lead assignment](../mens-d1-reconciliation-live-windows-20261124.md)
uses the newly authenticated CBBD results and slate to reconcile November 23/24,
save separate current analyses, verify the 2:50 PM four-task and 6:50 PM
25-task capture outcomes, and expose the exact remaining full-coverage gaps.
Preparation made read-only production checks and documentation updates only.

The reconciliation, original downloads and follow-up repairs are installed on
`590a028` after [required CI](https://github.com/dock108dev/predict/actions/runs/45515797394).
Production has separate current-evidence and saved-version navigation, dated
game and offer exports, and a missing-item ledger. The first two signed-in
saves are versioned and the earlier hashes still match. The occurrence ledger
counts 33 eligible Monday and 77 eligible Tuesday games, with both complete
denominators unknown. The Tuesday source-only Stanford–Colorado game remains
date-disputed. See the lead assignment for the current live-check state.

The 2:50 PM Eastern observer verified all four planned men’s D1 members in
one physical request. All four returned and were visible in SQL before the
existing deadline, with four confirmed object credits and no retry. The
last persistence check was at +25.243 seconds. The independent 6:50 PM
cross-sport batch returned all 25 in one request and published 14 before
deadline. It published 12 of 22 eligible D1 checkpoints. The 11 misses remain
in the original ledger while an exact-receipt recovery appends separate paper
evidence for ten D1 games. The repaired runtime published four of four at
7:20 PM and 14 of 14 at 7:50 PM, including 11 of 11 eligible D1 at 7:50.
Independent SQL saw each before deadline. Repaired 25-member production
capacity remains unmeasured. The final signed-in Tuesday run `e54dd0c2`
contains 56 frozen, ten reconstructed and 11 pending of 77 eligible games.
Its dated game export and 16,018-offer download verified. The remaining work
is tied to future capture and finals observations, source coverage and the
next naturally comparable 25-member production load. See the lead assignment
for the evidence ledger, exports and exact limits.

At the November 24 1:19 p.m. Eastern observation, CBBD remained active. Monday
had 32 source-eligible rows, 27 exact provider matches and five schedule conflicts, versus 33 provider-known
eligible games. Tuesday had 77 source-eligible rows, 73 matches, three schedule
conflicts and one source-only row, versus 77 provider-known eligible games.
Both complete expected populations remained unknown. Current Tuesday had six
eligible frozen captures and 71 upcoming; its original saved snapshot still
had three. Both later clusters were still upcoming at that observation.

## CBBD source activated, November 24 at 1:14 PM Eastern

The owner supplied an authorized shared CBBD/CFBD credential. It is installed
in the collector's protected secret mount; the temporary local copy was removed.
The live `/info` check verified the shared monthly allowance. The source is now
active, with no application code change or service restart.

The scheduled November 23 `results_corrections` job succeeded at 1:13 PM.
A one-time November 24 `schedule_activation` job succeeded at 1:14 PM through
the normal guarded scheduler, leaving recurring jobs unchanged. Retained
responses contain 47 Monday rows (32 eligible, 13 excluded, 2 unresolved) and
86 Tuesday rows (77 eligible, 9 excluded). Both original hashes verified.
The source ledger records two metered calls, no held/unknown dispatches and no
retries. Complete expected-slate coverage and larger live capture capacity
remain unverified; neither is implied by credential activation.

## Men’s D1 operating loop deployed

Web, collector and archive run
`3da369b5cdeaf34d50e8c784b3133af99cb69e38` after
[required CI and deployment](https://github.com/dock108dev/predict/actions/runs/45451724362).
The signed-in Data, Research and Settings walkthrough passed. The delivered
coverage slice remains reviewable.

- The controlled four- and 25-task clusters both completed within the existing
  60-second window using one physical request each. In the pinned serial
  baseline, 22 of 25 completed. Independent claims, original receipts and
  account and storage guards remain in effect.
- The 12:50 PM Eastern live batch persisted both games by +8.920 seconds
  with one request and two object credits. The 2:50 and 6:50 PM windows
  still need their own measured outcomes. Persistent, read-only observers cover the capture
  windows and the next slate and prior-day finals turns.
- Recurring CollegeBasketballData collection is wired into the existing
  scheduler. Production is disabled until an authorized existing key is
  available and its allowance check passes. The complete expected slate
  remains unknown. Sports Reference remains disabled.

The [assignment and operating record](../mens-d1-coverage-completion-20261124.md#operating-loop-continuation)
has stage timings, account evidence and result boundaries.

## Historical starting point for capture and slate work

This section preserves the state at the start of the operating-loop assignment.

The deployed coverage slice is available for owner review. A November 24
12:28 PM Eastern read-only server check still forecasts 4 tasks at 2:50 PM
(74.804 seconds of serial p95 service against the existing 60-second window),
and 25 tasks at 6:50 PM (22 NCAAB, 467.523 seconds). These are conservative
success-history estimates, not observed future misses. One and two tasks,
respectively, lack dedicated storage reservations; fresh admission may still
be possible under existing headroom and guards.

Next engineering should address the full serial claim/acquisition/calculation/
persistence path and establish recurring permitted slate/results ingestion.
Public CBBD receipts currently supply retrospective evidence; the scheduled
Sports Reference path remains disabled. No further accounting/UI expansion is
required to review the delivered slice. See the continuation scope and stopping
conditions at the end of the [assignment](../mens-d1-coverage-completion-20261124.md).

## Men’s D1 coverage slice deployed

The [coverage assignment and operating record](../mens-d1-coverage-completion-20261124.md)
contains the source, capture, market, reference and trade-evidence reconciliation.
The source and capture views separate current evidence from the immutable
November 23 corrected run and November 24 saved snapshot. Production runs
`b25586946517674a49d1ee631d3a282e02f50abb` on the three application roles after
the [passing release retry](https://github.com/dock108dev/predict/actions/runs/45445919672/attempts/2).

CollegeBasketballData supplies dated source evidence for 32 and 77 eligible
rows, with one official Eastern date discrepancy on each date. Both complete
expected-slate denominators remain unknown. Sports Reference remains disabled
pending source permission and configured Firecrawl access. Recurring ingestion
requires an active, authorized source. Venue-wide market inventory and actual
executable size remain unverified. The collector exposes its remaining
serial-capacity risk for the 6:50 PM Eastern cluster in Settings.

The November 24 12:20 PM window froze both games on the first attempt with
two scheduled SportsGameOdds requests, two confirmed object credits, and no
competing dispatches. At 12:21 PM the current Tuesday view had five frozen
and 72 upcoming provider-known eligible games. The saved snapshot still
has three frozen and 74 pending. The dated exports, immutable replay
witnesses and raw receipt hashes are recorded in the assignment.

- [November 23 coverage and output](https://predict.dock108.dev/data?evidence=mens-d1&scope=mens-d1&date=2026-11-23)
- [November 24 coverage and output](https://predict.dock108.dev/data?evidence=mens-d1&scope=mens-d1&date=2026-11-24)
- [Collector status and deadline forecast](https://predict.dock108.dev/settings#mens-d1-jobs)

### Historical 11:41 AM handoff baseline

The [five-priority implementation assignment](../mens-d1-coverage-completion-20261124.md)
was ready for engineering at this checkpoint. A read-only production refresh on November 24 at
11:41 AM Eastern confirms 33 eligible provider-known Monday games: 6 frozen,
20 reconstructed and 7 missing. Tuesday remains 77 eligible, 3 frozen and 74
pending. Neither date has an independently verified expected slate.

Corrected Monday scope has **26 evidence-bearing games** and **1,546 offers
lacking required reference evidence** (672 exact-pair gaps and 874 two-book
gaps), replacing the older 27 / 1,547 counts. Market completeness is unproven
for all 26; the existing false flag is conservative, rather than proof of
missing markets. Next work covers expected population, capture reliability,
returned markets, references and usable quote/fee/size evidence together.
Source activation must not hold up independent capture and accounting fixes.

This refresh changed planning documents only. Local main is `1431897`, with
[passing CI](https://github.com/dock108dev/predict/actions/runs/45435387664);
installed app roles remain healthy on `c75ffcd`. Sports Reference remains
disabled with zero Firecrawl requests, charges or holds. Current research
unreserved headroom is 364,754,617 bytes (347.9 MiB). The prior implementation
and its 11:09 AM observation below remain historical evidence.

## Deployed: men’s D1 daily coverage

The November 24, 2026 [implementation assignment](../mens-d1-daily-coverage-20261124.md)
starts from main `4cc9f745c193b3ef03a2fac1a589f510f1a4a566` and the deployed
Research workspace. The collector schedules daily imports and the Data view
accounts for retained games, captures, and results by date. The feature shipped
in `0e26f88bac69f0e7984a2dbeba46712a0ce3e9db` through
[main CI](https://github.com/dock108dev/predict/actions/runs/45432360098/attempts/2).
The installed follow-up is `c75ffcd52707699a7615decea903feadf799f376`
([release CI](https://github.com/dock108dev/predict/actions/runs/45434711197)).
The signed-in walkthrough verified the stored evidence, date selection,
variant selection, exports, reload, and the next scheduled job in Settings.

At 11:09 AM Eastern on November 24, retained evidence showed 33 eligible games
on November 23 (6 frozen, 20 reconstructed and 7 missing) and 77 on November 24
(3 frozen and 74 pending). November 23's corrected run contains 76 Best and
114 All venues tickets. November 24's retained snapshot contains 8 and 12.
Middle Tennessee–Southern Illinois is the eligible November 23 game with no
retained provider final, though Southern Illinois independently reported the
result. The assignment records dates, excluded and missed games, setup, and
verification. Local evidence includes a 115-row game reconciliation and signed-in
screenshots under `.local/mens-d1-20261124`.

- [November 23 in Data](https://predict.dock108.dev/data?evidence=mens-d1&scope=mens-d1&date=2026-11-23)
- [November 24 in Data](https://predict.dock108.dev/data?evidence=mens-d1&scope=mens-d1&date=2026-11-24)

Sports Reference ingestion is disabled pending permission for private hosted
use and verified Firecrawl account/access. Both dates' source-declared
denominators and cross-source matches remain open. Firecrawl recorded zero
requests, credits and incremental cost.

The phase 2 completion entries below are historical. Their former landing-page
and 128 MiB allocation observations do not override the current Research landing
page or the current 512 MiB research allocation. The broader model-comparison
backlog remains deferred beyond the inventory/result work explicitly assigned.

## Historical phase 2 completion

Phase 2 engineering, integration and engineer-led verification are complete.
The historical phase 2 deployed baseline was `6ed321157bb44dd98833deeaf246a371940477b8`.
All six foundation phases and the subsequent checkpoint experiment,
credit-saving acquisition policy and private-beta CI/CD are installed.

## Personal data workspace assignment

The [implementation handoff](../personal-data-workspace-handoff.md) is implemented
and installed from `b449e79` in this checkout. Final routes are `/data` (home),
`/experiments` and `/settings`; the [operating guide](../../personal-data-workspace.md)
describes game/capture/exact-bet navigation and legacy-link compatibility.
Trading results cover prediction markets against sportsbook references and
other prediction markets. Sportsbooks remain received reference-price evidence;
book-to-market and sportsbook-to-sportsbook result views are excluded.
Local verification, required CI/deployment and installed owner evidence are
recorded separately below. Phase 2 remains complete.

### Workspace completion and fresh start

Application commit [b4ef1f6](https://github.com/dock108dev/predict/commit/b4ef1f6f8f4b2b716e6002c9ca09cb9177637b83)
is installed. The required [CI/deploy run 45104792325](https://github.com/dock108dev/predict/actions/runs/45104792325)
succeeded on [e9bbf92](https://github.com/dock108dev/predict/commit/e9bbf9224b42eef6fcd4da07ad36fe64b0d3c928)
in 103 seconds, including replacement of all three application roles and health
of all four configured services. The first run passed its required checks but
refused SSH handoff when its remaining rollout allowance was 0.3 seconds short;
the retained failure is [45104365121](https://github.com/dock108dev/predict/actions/runs/45104365121).
Portable and PostgreSQL validation now run concurrently after baseline checks;
every required result is still joined and gated. The complete local change
selection passes in 16.1 seconds under that implementation (portable 7.6 seconds
and PostgreSQL 12.5 seconds overlap).

Before the owner-authorized reset, the actual installed UAB–Rhode Island journey
covered main/alternate lines, the Kalshi home −2.5 source price of −107, explicit
current-calculation unavailability, both frozen negative checkpoints, complete
export, Back/reload context and incomplete future capture. Its complete export
reproduced 6,157 immutable records and 34 numeric screening results at each of two
checkpoints offline. Native Chrome at retained 150% confirmed exact inspection
and download with remembered login; an isolated browser through the existing
private SSH access completed Back/reload, Settings and functional legacy-link
checks without interfering with the owner's Chrome activity. API reads reported
zero provider requests; scheduled acquisition remained independently owned.
Four browser journey fixtures, 23 existing control tests plus two subtests,
affected data/math/collection/SQL checks and focused CI failure/join tests pass.

The owner's later direction authorized a fresh observed-data population.
After verified matching server/Mac database and protected-state backups, the
active/public, retained and cohort market/research tables were cleared in one
explicit transaction without CASCADE. Source-only files were quarantined
recoverably. Seven protected SQL table signatures and 1,178 protected file
signatures were unchanged across the reset. Journal, account/quota/reservation/
hold/exposure state, settings, source Stop/pauses, scheduled-slot history,
provider credentials, migration hashes and both owner-login files were preserved.
The same reset transaction had first passed a rollback rehearsal on the private
snapshot. The restarted services are healthy; archive capture, mount and identity
were verified under the existing archive environment.

Fresh installed observation: November 22, 2026, about 10:33 PM Eastern. Data and
Experiments each show zero games; the new immutable policy requests ten selected
sportsbook references plus four supported trading markets, solely through SGO.
The unchanged 128 MiB research cap has 134,208,348 unreserved bytes after initial
metadata. Next discovery is 10:50 PM Eastern under the preserved :20/:50 schedule.
There is no fabricated fresh T−10 pair or outcome; new evidence follows its
ordinary schedule. Old screenshots/exports prove the pre-reset journey and are
not current-population claims. Detailed private evidence and backup manifests
are under `.local/personal-workspace-20261122/`.

The [NCAAB model and game-log backlog](../ncaab-model-research-backlog.md) is
deferred planning, not an active implementation or unfinished phase 2 requirement.
It does not enable new feeds, backfills, subscriptions or runtime changes.

## Completed operating state

- Discovery runs :20/:50 each hour, 24/7 Eastern, only when its durable slot is due.
- One full initial snapshot within 24 hours of start is followed by scheduled
  T−10 capture; first observation is not necessarily T−24h. No separate saved-game
  alternate refreshes or repeated Live polling remain. Discovery still bills
  returned known games. Bounded postgame checks remain enabled.
- Research/details/plots/export and historical Live inspection work; default
  EV/Arbitrage reads use Monitor. Browser reads are passive.
- All four services are healthy; the final installed observation confirms 115
  migration hashes, matching role fingerprints, preserved Stop/pauses and
  86 interrupted ledger rows representing 94 account objects. Five valid
  distinct checkpoint pairs were retained at that observation.

[Required CI/deployment run 45093123941](https://github.com/dock108dev/predict/actions/runs/45093123941)
succeeded on `6ed3211` in **102 seconds** for the complete job, including actual
web/collector/archive replacement. It supersedes the earlier 73-second reused-image
run as changed-role timing evidence. Setup plus focused validation fell from 36
to 17 seconds using the same hash-locked dependencies through uv.

Normal CI is one main-only job with a two-minute timeout, focused data/math/
collection/deployment checks, source-identified role images, private proxy
validation, pinned manifests, current-main and installed-health checks. Broad
regression/public-user journeys and disposable Compose rehearsal are manual-only;
removal-only tests are not routine requirements. Old tests/workflows are preserved
in Git and a verified private 803-file archive. Pending schema changes require
the explicit backup/migration maintenance path before normal fast deployment.
See [CI](../../CI.md) and [server operations](../../hetzner.md).

The installed evidence is dated November 22, 2026, 8:13:50 PM Eastern and retained
privately at `.local/ev-experiment-20261122/final-discovery-installed-6ed-check.json`.
Its 10,225,788 unreserved research bytes (about 10.2 MB) are under the unchanged
128 MiB logical cap, separate from roughly 21.2 GB physical free disk. Counters
are dated observations, not a guarantee of continuous future coverage. No cap
increase or automatic eviction follows from compression or server cleanup.

Model accuracy/calibration, comprehensive NCAAB game logs, executable liquidity
and profit remain unproven research topics. Pending sporting outcomes, refused
or missed captures and finite retention stay visible; they do not reopen the
completed engineering milestone. Pacers–Knicks remains explicitly missed.

## Historical implementation sequence

The checkpoint descriptions below preserve the earlier integration sequence.
Their pending deployment/CI wording is historical; the completion above governs.

The assignment was the first-observation versus T−10 EV experiment.
The latest owner steering keeps 24/7 :20/:50 discovery while removing separate
saved-game refreshes until T−10. The owner explicitly accepts that league
discovery still bills returned known games; it cannot exclude arbitrary saved
IDs. First full snapshots and bounded sporting-result follow-up remain.
The phase 2 foundation below is completed historical implementation evidence.
Current policy and operating details are in `docs/ev-checkpoint-experiment.md`.

| Historical checkpoint | State at that stage | Evidence tracked |
| --- | --- | --- |
| Versioned policy and scheduling transition | Integrated and installed, migration 115 | Immutable activation, old history preserved, primary scheduler replaced |
| Guarded early/late acquisition and coverage | Deployed; Magic–Wizards and UAB completed both scheduled checkpoints | Actual nine-book full-alternate request/receipt/persistence clocks, explicit timing/completeness caveats |
| Exact identity, sign selection and cross-reference math | Integrated; real exports reproduce offline | Independent branches, unavailable and chronology cases; final focused checks include 37 PostgreSQL tests and 32 portable tests plus 10 subtests |
| Comparison, source context, observed plots and exports | Installed native 150% and mobile checks passed | Complete native-click export and offline reproduction of both real snapshots |
| Scheduled operation, outcomes, storage and deployment | Corrective product revision `a8a482f` deployed; required hosted CI tracked on final integration revision | Both live pairs retained; append-only Pittsburgh baseline correction verified; lossless encoding reduces measured pair by 84.7%; no cap raise or historical rewrite |

Deployment run `45088113403` installed `a8a482f` through the existing workflow.
All 115 migration hashes match. The stale asset-delivery assertion from initial
CI `45084819231` was reproduced and corrected: each Research script must call
its own endpoint; all existing delivery checks remain. Its focused suite passes
eight tests and four subtests. The coordinated personal-server CI/CD change
follows the owner's newer two-minute normal-release direction: focused required
checks and deployment, with full regression assurance reported separately. The
combined final-main GitHub check is the source for hosted completion, separate
from installed proof. The final summary query counts only valid distinct
checkpoint pairs; aliases, missed tasks and superseded schedules cannot inflate
completion or measured runway.

The research allocation remains finite. Legacy evidence and existing late
reservations nearly fill 128 MiB; the compact format reduces future writes but
does not reclaim prior rows. Capacity refusals are reported and are not retried
with later observations. Export preserves every retained game revision and its
dependencies. There is no new cap, eviction, service or profitability gate.

The live stopping condition comes from the owner's explicit two-checkpoint
verification request. No positive cases, minimum early lead time, completed game
outcome, or extra observation duration is added. The late tolerance and postgame
attempt limits are versioned engineering policies, not review gates.

Owner direction: November 22, 2026 pasted assignment. This is the completion
record for that implementation. The audit and implementation proposal are dated starting
evidence, not proof of present runtime. Work stays on `main` in this checkout.

| Phase | Work | State | Completion evidence |
| --- | --- | --- | --- |
| 1 | Reconcile plans, recover maintenance, measure acquisition/archive gaps | Complete; deployed scheduled receipt and export verified | Bounded low-headroom regression; actual candidate disposition; deployed scheduled receipt through admission and export |
| 2 | Received-data catalog, exact inspection and export | Complete; local and installed passive flows verified | Normal operator flow includes nonpositive, missing fee/reference, unmatched and unavailable rows; passive reads |
| 3 | Bounded original responses and explicit capabilities | Complete; normal scheduled capture and exact reparse verified | Reparse retained bytes, caps/retries/gaps, requested vs unsupported fields; no weakened normalized ingress |
| 4 | Frozen calculations and coherent evaluation probabilities | Complete; exact, SQL, authentic v6 and offline export reproduction verified | Independent exact examples and policy reproduction; existing conservative screen preserved |
| 5 | Prospective population, causal replay, outcomes and scoring | Complete; installed automatic retention recovery and offline population reproduction verified | 1,159 declared cases / 259 events; 507 due / 652 pending at 22:12 UTC; prior gaps retained; 428 new observations / zero refusals after measured allocation repair |
| 6 | One additional book and bounded game/player case; detached historical consumers | Complete; real BetOnline/game-result chains and E5 detachment verified | Full source/identity/retention/inspection/evaluation trace; fixture vs live labeled; no broken imports/assets/migrations |

## Historical review blockers and stopping conditions

The owner cannot review the requested outcome while collection fails before
dispatch, received SGO data is absent from raw inspection, or research cannot
freeze and reproduce its inputs. These are agreed engineering needs. They do
not depend on positive EV, actual trading, calibration claims, or public launch.

Before a costly run, name the changed behavior and unresolved question. For
recovery, the earliest sufficient deployed observation crosses the actual
maintenance and scheduled collection transitions and establishes a new receipt,
admission and export. No unrelated multi-hour window or fixed sample count is
added. Repository CI remains its own check; fixtures do not establish live
coverage or predictive quality.

## Scope decisions

- Reuse existing PostgreSQL, exact math, current rows, raw/details/Admin and journal
  timing rules. Freeze decorative expansion. Preserve useful existing routes.
- Preserve all private evidence, credentials, controls, account/quota/reservations
  and unresolved holds. No archive, database or journal purge.
- $50/week is the working dollar envelope; SGO consumes $30/week. Existing
  hosting/services must be accounted before additional spend. No new paid
  service is selected; use actual existing data first. Credit guards remain
  separate from dollars.
- Historical plans retain bugs and evidence but no longer set milestone gates.
  See [archive decisions](archive.md) and [historical next steps](historical-next-steps-20261122.md).

## Evidence and continuation

Phase changes and verification were recorded here and in the technical handoff.
Local tests, commit/push, hosted CI, installed behavior, research validity and
actual fills are separate claims. No owner review is requested while known
agreed engineering remains.

Phase evidence is recorded in [progress](progress.md) and the [research operating guide](research.md). Final installed/CI evidence will remain distinct from local implementation.

All six engineering phases are integrated on `main`. Earlier installed `2a3e218` was
healthy with migration 113 and a completed automatic research pass. Its complete
daily evidence export contains 2,575 immutable records and reproduces 1,728
distinct snapshots offline. A narrow CSS fix addressed the cohort export
button at the owner's 150% browser zoom; its installed check and the required
hosted CI closeout were tracked separately and are now superseded by the final
installed `6ed3211` and successful 102-second required run above.
Historical observation gaps, finite storage and missing native price history
remain explicit operating limitations, not fabricated successful coverage.


## Owner follow-up: Open game and fee assumption

The original installed single-navigation journey did not catch overlapping reads.
The owner reported a 429 on Open game: each navigation reread the list and the
browser retried any token-bearing error, including admission rejection. The new
controller serializes navigation, reuses its captured list and refreshes only an
expired snapshot. Regression cases for duplicate reads and 429 retry fail on the
previous controller and pass on the repair. The unchanged four-slot server limit
now waits within the existing read deadline rather than rejecting normal bursts.

Default Data now shows trading markets, sportsbook reference coverage and best
stored EV. A status filter qualifies games before full game context is rendered;
opening one no longer discards reference or nonpositive observations.

Include fees defaults off, per the owner's later instruction. The durable setting
retains existing fee code and schedules; zero-fee cashflows and mode revisions are
captured explicitly. Turning fees on uses the prior fee model. Current working
calculations are invalidated and queued without acquisition; immutable historical
checkpoints and their exports are preserved. Missing non-fee inputs remain
unavailable. NCAAB models and game logs remain deferred.

Focused evidence includes real retained-data Open game, exact inspection and Back
using one list read; busy/expired/overlapping navigation; four-slot admission;
zero/nonzero fees, native contract grids, on/off invalidation and offline export
reproduction. The genuine 6,157-record historical bundle still reproduces both
checkpoints unchanged. Hosted deployment and final installed follow-up evidence
are reported with the follow-up commit/run, separately from these local checks.

### Installed follow-up evidence

Application commit `6044281b5c61eee84f741928e599f5e5a590b396` is installed.
Normal [CI/deploy run 45109399267](https://github.com/dock108dev/predict/actions/runs/45109399267)
succeeded in **92 seconds** (04:02:11–04:03:43 UTC). The unchanged four service
roles are healthy; the release actually replaced the application images. Local
normal checks passed in 17.064 seconds: 264 portable tests plus 41 subtests and
32 PostgreSQL tests plus three subtests, with lint/workflow/secrets passing.

Installed follow-up verified 49 freshly collected games, the owner's expired
bookmark recovering, the useful default summary, Open game without another
list read, full calculation-status context, exact export, reload and Back, and
the off/usable Settings switch. The isolated browser used an 800 CSS-pixel
viewport at 1.5 device scale for the 1200-pixel 150% layout; this is separate from
the earlier native owner's retained-150% journey. All observed read/export APIs
reported zero provider requests, with no browser errors. Public unauthenticated
access remains 401 and both proxy authentication file hashes are unchanged.

The installed current calculation queue was empty with **860 numeric zero-fee
calculations and zero numeric fee-enabled/legacy calculations**. One genuine
Prophet Exchange example at +285 committed $100 and returned $385 in the win
state, using recorded probability 85/319: exact EV 3/116 (+2.59%), with every fee
zero. Mode, source clocks and exact revision are in the matching downloaded
export. The dedicated disposable tests prove enabling fees restores nonzero
fees and that disabling them rebuilds the same source prices without acquisition.

Fresh T−10 comparisons await their actual scheduled captures. Early checkpoints
captured before this later fee instruction retain their original assumption;
new checkpoints record the actual selected mode. NCAAB model/game-log work
remains deferred. Private screenshots, exports, normal-CI artifacts and installed
journey receipts are in `.local/personal-workspace-20261122/`.


## Historical private research beta launch

At the first-beta closeout, the November 23–29 NCAAB paper campaign was running.
November 23 was reconciled and graded, November 24 was partially graded, and
November 25–29 were scheduled. See the
[first-beta closeout](../predict-first-beta-closeout-20261124.md).
