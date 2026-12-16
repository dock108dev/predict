# Predict redesign delivery

The assignment covers the operating product, its research methods, and the evidence needed to review both. Engineering status and owner acceptance are recorded separately. Owner acceptance is pending for every workstream.

## Novig final ten minutes

Engineering started December 15, 2026 on the sole `main` checkout at
`9a3bedd9b52ab1b033186c16c69d89b7bc71c896`. The 168-hour paper-only campaign
was deployed and activated that evening. The hosted Experiments page and
collector have both acknowledged it. Tonight's engineering priority is
the running Novig experiment. Other product work is deferred. The cash
configuration is disarmed.

| Workstream | Interface owner | Status |
| --- | --- | --- |
| Paper and quantitative analysis | Paper engineer owns campaign, decision and report contracts | Active and saving paper decisions |
| Price and reference audit | Audit engineer owns retained quote and direct-site evidence contracts | Hosted capture and frozen audit readback verified |
| Execution and controls | Execution engineer owns intent, reconciliation and reservation contracts | Disarmed preview and hosted mock verified |
| Experiments and Settings | Interface engineer owns rendered workflows and independent verification | Signed-in hosted workflow verified |

See the [operating tracker](../engineering/phase2-20261122/queue.md#active-experiment--novig--final-10-minutes)
for the exact campaign interval, collector readback, and release evidence.
Automatic expiry closes new decisions and saved tickets remain eligible for
grading. Results review follows the observation window.

## Baseline

The starting checkout is clean on `main` at `18b325b3`. The [hosted release workflow](https://github.com/dock108dev/predict/actions/runs/49182866998) succeeded for this revision. An unsigned request to the hosted app returned HTTP 401. The local read-only workspace on port 8784 returned HTTP 200 for Markets, Data, Experiments and Settings. It had acquisition disabled and no discovered paper campaign. The owner’s hosted screenshots establish the populated before state. Local Playwright viewport captures are in `.local/predict-redesign/before` for 390, 768 and 1440 CSS pixels.

Before changes, `pytest -q tests/test_paper_results.py tests/test_paper_first_decisions.py tests/test_paper_campaigns.py tests/test_dashboard_security.py tests/test_ev09_asset_delivery.py` passed 52 tests and six subtests. These cover retained paper results, first decisions, campaigns, browser request guards and installed assets. They do not establish fresh provider collection or a naturally qualifying trade.

Predict serves static HTML and native browser modules through aiohttp from the same checkout. PostgreSQL holds the current board, source receipts and immutable paper decisions. The ledger joins decisions to grades for the same game, schedule, target and current outcome. Caddy authenticates the single hosted owner before proxying. The operating tracker is `docs/engineering/phase2-20261122/queue.md`. [Local security](../security.md)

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
