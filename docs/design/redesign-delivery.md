# Predict redesign delivery

The assignment covers the operating product, its research methods, and the evidence needed to review both. Engineering status and owner acceptance are recorded separately. Owner acceptance is pending for every workstream.

## December 19 · Workspace cleanup assignment

Planned from `b8db3438739a46275ce33d8a1ef2ad2e07b5041f`. Keep Markets,
Upcoming games, and Experiments in the product. Retire Game scores and the
general Market history browser from Games and retire Watchlist and its save
actions. Keep exact quote and ticket evidence reachable in context.

Scope future automatic sporting results to exact occurrences backed by
durable experiment tickets. Preserve pregame acquisition, existing grades,
source receipts, and venue settlement evidence. Make Admin the main entry for
controls, operating records, data flow, mapping diagnostics, and the existing
read-only database viewer. Group display preferences within Admin.
[Engineering queue](../engineering/phase2-20261122/queue.md#december-19--workspace-cleanup-assignment)

## December 19 · Verify from Markets

Novig rows now offer Verify in the desktop table and the quote panel on
phones. The read-only comparison reopens the exact quote, reads Production
and signed Paper, and shows separate stake and net-win bases. No export or
experiment decision is required. The guarded `b8db3438` installation passed
the signed-in Markets check and desktop and phone regression coverage.
[Hosted verification](../engineering/novig-one-quote-20261219.md#verify-from-markets)

## December 19 · One Novig quote through Win $25 and Paper

Markets and Games share the committed Production quote, exact line role,
source clocks and execution status. Win $25 freezes that revision with
the complete exact SGO evidence and its $25 net-win calculation. Paper
rechecks the approved economics and full-size limit before dispatch.
The existing saved campaign and its December 22 cutoff govern the run.
Local web and guarded hosted web, collector and archive run
`fdda4cb0b3f85bc6093dc893eb4fe1b61a808d0c` at schema 154.
The workflow and signed-in screens passed. A live
read-only check traced displayed positive, negative and rounded-zero EV
outside campaign selection. The verifier accepts exact Markets evidence
links and exports at any displayed EV.
[Implementation, trace and verification](../engineering/novig-one-quote-20261219.md)

## Current review · Novig and SportsGameOdds

The [hosted flow audit](../engineering/novig-sgo-flow-audit-20261219.md)
traces Novig prices and the configured SGO EV inputs through Markets,
Games and Win $25. It records the shared working store, reader-specific
expiry and main-line rules, and the proposed quote authority and
environment decision. The study used read-only runtime evidence.

The lead-engineer handoff scopes implementation to Novig and the existing
SGO EV policy. Reuse the current working tables, unify exact quote validity
and main-line classification, and trace the Production-backed signal
through Win $25 and its existing Paper execution guard. Keep Production
execution read-only. Preserve the active Paper control and campaign history.

## Current review · Quote-to-order parity

The verified dashboard EV must nominate the experiment's trade. Win $25
attempts the same selection on Novig Paper at a $25 net-win size and
records the displayed EV, Paper preflight EV and fill or skip. The review
covers Markets, Games, experiment decisions and execution. The December
19 audit found 15 of 15 replays using the original revision and 14 of 15
decisions beyond their original venue-receipt deadline. A current sample
found Markets and Games aligned on three exact quotes, while fresh
Production checks found two size changes and one paired Paper price
difference. The permanent design, evidence boundaries and rollout are in
`docs/engineering/novig-quote-to-order-parity-20261219.md`. The owner
confirmed that the existing Paper automation should keep running.

## December 18 · Automatic Novig Paper orders

Wire new qualifying decisions from the running Novig Win $25 baseline to
the play-money exchange. The owner chose a full-size fill-or-kill order or
a recorded skip. Experiments will link the original modeled decision to
the exact Paper order and its reconciled fills. The current assignment is
in `docs/engineering/novig-paper-execution-20261218.md`.

## December 18 · Pregame game matching

Local candidate `723d98963e95d37ec2d2aced9f80ebcd875f12ff` groups
Cincinnati–Alabama from six entries to one and Colorado State–Nevada from
two to one. Games and Markets use shared occurrence membership. Exact
provider event, kickoff, league, offer and revision evidence stays with each
price. The signed-in replay exercises the full and shorthand names at 390 px
and 1280 px. The normal local web role serves the candidate on port 8786.

The retained sportsbook replay found 332 exact references across the 356
Cincinnati offer identities at the original pregame clock. Native book
revisions from that clock rotated out. A separately dated retained-book
replay modeled 291 of 356 offers at the $25 posted-price budget with retained
venue fees. The source-only Piedmont–Charleston Southern game remains
visible. Paper decisions and grades remain tied to their frozen evidence.
The hosted Novig paper week continues on its existing revision and owner.
[Engineering plan, evidence and scope](../engineering/pregame-occurrence-matching-20261218.md)

The screenshot follow-up adds Binghamton–Niagara and New Haven–Stony
Brook to the signed-in Games and Markets replay at both widths. Local
revision `0bc966716fa9e6868a4c4f68ebed4024ee245d93` shows each once. New
Haven detail retains the Novig source records at both exact start times.
[Screenshot follow-up and evidence](../engineering/pregame-occurrence-matching-20261218.md#follow-up-on-the-630-pm-ncaab-slate)

The authorized hosted release of `0bc966716fa9e6868a4c4f68ebed4024ee245d93`
passed signed-in Games and Markets verification at phone and desktop
widths. Colorado State–Nevada, Binghamton–Niagara and New Haven–Stony
Brook each appeared once in both places. New Haven detail kept both exact
Novig starts under one game.
[Hosted verification](../engineering/pregame-occurrence-matching-20261218.md#authorized-hosted-release)

## Novig final ten minutes

Engineering started December 15, 2026 on the sole `main` checkout at
`9a3bedd9b52ab1b033186c16c69d89b7bc71c896`. The 168-hour paper-only campaign
was deployed and activated that evening. The hosted Experiments page and
collector have both acknowledged it. Engineering prioritized the Novig
experiment during activation. The cash configuration is disarmed.

| Workstream | Interface owner | Status |
| --- | --- | --- |
| Paper and quantitative analysis | Paper engineer owns campaign, decision and report contracts | Active and saving paper decisions |
| Price and reference audit | Audit engineer owns retained quote and direct-site evidence contracts | Hosted capture and frozen audit readback verified |
| Execution and controls | Execution engineer owns intent, reconciliation and reservation contracts | Disarmed preview and hosted mock verified |
| Experiments and Settings | Interface engineer owns rendered workflows and independent verification | Signed-in hosted workflow verified |

Open [Experiments · Novig paper week](https://predict.dock108.dev/experiments?view=novig-week)
for the campaign interval and current status. The
[paper experiment guide](../paper-experiments.md#novig-week-report) explains
the frozen evidence and the report export.
Automatic expiry closes new decisions and saved tickets remain eligible for
grading. Results review follows the observation window.

## Baseline

The starting checkout is clean on `main` at `18b325b3`. The [hosted release workflow](https://github.com/dock108dev/predict/actions/runs/49182866998) succeeded for this revision. An unsigned request to the hosted app returned HTTP 401. The local read-only workspace on port 8784 returned HTTP 200 for Markets, Data, Experiments and Settings. It had acquisition disabled and no discovered paper campaign. The owner’s hosted screenshots establish the populated before state. Local Playwright viewport captures are in `.local/predict-redesign/before` for 390, 768 and 1440 CSS pixels.

Before changes, `pytest -q tests/test_paper_results.py tests/test_paper_first_decisions.py tests/test_paper_campaigns.py tests/test_dashboard_security.py tests/test_ev09_asset_delivery.py` passed 52 tests and six subtests. These cover retained paper results, first decisions, campaigns, browser request guards and installed assets. They do not establish fresh provider collection or a naturally qualifying trade.

Predict serves static HTML and native browser modules through aiohttp from the same checkout. PostgreSQL holds the current board, source receipts and immutable paper decisions. The ledger joins decisions to grades for the same game, schedule, target and current outcome. Caddy protects hosted owner access. [Local security](../security.md)

## Work breakdown

| Workstream | Owner | Depends on | Engineering status |
| --- | --- | --- | --- |
| Baseline, shell, Settings and Administration | Lead engineer | Installed app and route inventory | Integrated and verified locally |
| Reference research, workflow inventory, design exploration | Design lead | Baseline and owner examples | Integrated and verified locally |
| Markets, game context, followed observations | Markets implementation | Retained quote contracts and selected design | Integrated and verified locally |
| Analytics, population lineage, model validation | Quantitative implementation | Immutable decisions and exact grades | Integrated and verified locally |
| Results, Analysis, Ledger and Comparison | Lead engineer | Analytics contract and selected design | Integrated and verified locally |
| Independent prototype and two rendered review cycles | Independent design reviewer | Rendered alternatives, then integrated surfaces | Two integrated cycles closed at 89/100 |
| Independent numerical and operational review | Independent quantitative reviewer | Implemented models and synthetic cases | Five findings closed on independent re-review |
| Regression, accessibility, responsive and release | Lead engineer and independent reviewers | Integration and review findings | Baseline, scoped regression, and release preparation complete |

## Decisions and risks

- Keep the existing Python and browser stack. Use the sole `main` checkout, the existing app runtime, and disposable fixtures for reproduction.
- Preserve deep links to retained observations, exact receipts and original decisions. The product navigation can change without changing evidence identities.
- Compare actual and expected P&L on the same priced, settled population. Show non-comparable, pending and unevaluated records explicitly. Existing scheduled decisions, grades, and fee calculations own historical semantics.
- Treat observed size and any paper return as research evidence. Price charts require timed observations and exact identity. Broader market calibration, matched comparisons, and closing-price research require their own corresponding coverage.
- The hosted deployment authenticates the only owner. The local app uses the established trusted loopback boundary. Dedicated administration routes and navigation must preserve both boundaries.
- The assignment's two independent design cycles and 85/100 score apply to delivery readiness. A design cycle ends when a reviewer has exercised the required rendered routes and recorded evidence and disposition. Functional evidence uses the shortest reproduction of the changed behavior. No fixed live observation period is needed for isolated presentation or analytical changes.
- Pushes to `main` trigger hosted release. Keep local checkpoint commits reviewable and run release checks before publishing the integrated product.

## Review evidence

The [canonical specification](../../DESIGN.md) applies to the installed routes. The [design research](research.md) records alternatives, and the [design review](reviews.md) records the two integrated cycles. The [quantitative review](../research/independent-review.md) documents exact population reconciliation and numerical remediation. [Market data contract](../data/market-observations.md) · [Analytics data contract](../data/experiment-analytics-contract.md)

Chromium reviewed the integrated product at phone, foldable, tablet and desktop widths, with light and dark themes and a 200% text reflow probe. WebKit replayed Results, original ledger math and Analysis at 390, 768 and 1440 CSS pixels. A chart redraw triggered an undelivered ResizeObserver warning in WebKit. Scheduling redraws with animation frames closed that case across all three widths.

The owner’s private review package retains the exact hosted metrics and before-and-after captures. Qualifying late market comparisons and complete schedule coverage remain dependent on retained evidence. All engineering review statuses remain separate from owner acceptance.

## Owner feedback on December 14

- Adopted the white and neutral gray workspace in `DESIGN.md` with blue for navigation, actions and focus. The earlier rendered reviews describe their respective candidates.
- Upcoming Games pages the schedule before reading prices unless an odds filter determines membership. Unknown venue lines need a published sportsbook reference before the query reads the snapshot for main-line evidence. A slower source can time out independently while the schedule and prices from the other source remain available.
- An odds-filtered result from a partial price read counts matches from available prices. During a partial refresh the last complete filtered page stays visible with the source-delay notice.
- The Markets board shares a common fee budget across rows when the amounts match. The study shows the prediction range beside its assessment, shortens the ledger labels and exposes market-history calculation counts on demand.
- The follow-up rendered review checked the neutral palette at 390 and 1280 CSS pixels in both themes. It identified an unlabeled mobile size, repeated sample counts in Analysis, and repeated capture timestamps. The revisions restore a mobile size label, give the distribution its shared sample and range columns, and place checkpoint links in a capture-trail disclosure. The ledger keeps its game search visible and opens advanced filters on demand.
- The active campaign’s missing late-price and sportsbook-dispersion statistics trace to unavailable exact book evidence in the current snapshot store. Its two pending grades traced to outcome requests refused before dispatch by the retained-evidence capacity guard. Both require their original evidence for analysis or grading.
