# Predict design research

## Starting point

The December 14 owner screenshots show three tasks repeatedly interrupted by the page structure. Market scanning requires reading percentage and American odds in the ask cell, then opening a sticky detail panel to find the sportsbook that supports the fair price. The panel can open beside coverage diagnostics far down the results. In Data, the game comparison and history feel like different products, and old collection attempts can appear alongside captures with prices. Experiments begins with a trade ledger. The three headline numbers show paper P&L, expected P&L and the comparison count, but a user must change views to understand the study, sample coverage or pending outcomes.

The ordinary app is server-served HTML with route-specific CSS and JavaScript. Quote, saved-history and experiment interactions already have distinct working paths. Preserve those paths and source states while improving presentation. The current repository describes the same flow and the exact shared-data boundaries. [Existing workspace guide](../personal-data-workspace.md)

## Evidence and implications

| Evidence | What it supports for Predict |
| --- | --- |
| Research preprint, 2026. Shin et al. analyze homogenization risk across web generation workflows and use case studies to illustrate checkpoints that challenge defaults. The work motivates distinct prototypes and independent critique. Its case studies do not quantify which Predict layouts work better. [Microsoft Research](https://www.microsoft.com/en-us/research/publication/interrogating-design-homogenization-in-web-vibe-coding/) | Hold task and data constant, then change navigation, analysis priority and detail behavior across prototypes. Choose based on observed task performance. |
| Vendor engineering guidance, 2025. Anthropic describes how source context and deliberate visual direction can steer habitual generation choices. This is product-specific practitioner experience. [Anthropic](https://claude.com/resources/articles/improving-frontend-design-through-skills) | Give engineering a canonical specimen with exact numeric hierarchy, whitespace and action placement. A list of banned fonts would substitute one stylistic default for another. |
| Practitioner catalog and essay. The public Impeccable catalog classifies recurring visual, typography and layout patterns; Bakaus describes why iterative visual adjustment still matters. Neither supplies a validated quality scale. [Impeccable catalog](https://impeccable.style/slop/) · [Bakaus essay](https://www.paulbakaus.com/impeccable-by-design/) | Use the catalog as prompts in critique. Retain radii, borders or panels where grouping, control recognition, or focus genuinely benefits. |
| Usability guidance. NN/g frames recognition as lower effort than recalling hidden actions, labels or position. [Nielsen Norman Group](https://www.nngroup.com/articles/recognition-and-recall/) | Keep the four price metrics visible, make sportsbook provenance explicit, and label Results and Paper Trade Ledger directly. Disclose the source calculation locally. |
| Component guidance and working demo. Carbon places actions that affect the whole result set in a table toolbar and keeps row operations contextual. [Carbon](https://carbondesignsystem.com/) · [Rendered DataTable demo](https://react.carbondesignsystem.com/iframe.html?id=components-datatable-toolbar--default) | Group search and filters above the table. Make the selection the detail link and place Follow with the quote it changes. Retain semantic table headers. |
| Graphic design reference. The Financial Times chooses charts based on the analytical question. The original tree could not be opened through the research connector. The repository README and English source PDF resolved. [Financial Times README](https://github.com/Financial-Times/chart-doctor/blob/main/visual-vocabulary/README.md?plain=1) · [English visual vocabulary](https://raw.githubusercontent.com/Financial-Times/chart-doctor/main/visual-vocabulary/Visual-vocabulary-en.pdf) | Use cumulative change for the recorded path, a distribution for predictive outcomes, and a reference table for exact sportsbook comparisons. Make missing observations and prediction assumptions apparent. |
| Web standard. WCAG 2.2 is a W3C recommendation, including reflow, contrast, visible focus, unobscured focus and target size. [WCAG 2.2](https://www.w3.org/TR/WCAG22/) | Test narrow and enlarged-text layouts, keyboard focus and chart alternatives. Use color and signed values or text together. Prefer at least 44 CSS pixel primary touch targets where space allows. |
| Research product reference. QuantConnect exposes cumulative equity as a first-class result and connects result navigation to trades and detailed statistics. Its report is a separate presentation for interpretation. [Backtest Results](https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/results) · [Backtest Report](https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/report) | Make Results the default. Place Results, Analysis and Ledger within the same experiment context. Use matched settled populations for paired series and disclose population in charts. |

### Rendered reference inspection

Chromium rendered these public interfaces at 1440 × 960. The observed decisions inform Predict. The reference artwork and layouts stay in their original products.

| Reference | Rendered observation | Adopt for Predict |
| --- | --- | --- |
| TradingView Supercharts | AAPL chart and watchlist remain visible together. The watchlist columns support scanning without opening a chart settings menu. The many corner controls compete for attention in a quick single-quote task. [TradingView AAPL](https://www.tradingview.com/chart/?symbol=NASDAQ%3AAAPL) | Use alignment and one obvious quote-entry action. A desktop inspector may retain the list context when width permits. Avoid a permanent tool rail. |
| FRED series page | Chart, date bounds, observation frequency, download and units are visible together. The original source is beneath the plot and a solid blue series is distinct from contextual recessions. [FRED effective federal funds rate](https://fred.stlouisfed.org/series/FEDFUNDS) | Put axis units and source or population beside the plot. Make underlying values available. Use a visible zero and distinct actual/expected line styles. |
| QuantConnect backtest Results docs | The rendered reference groups equity and trades as connected views. The report documentation adds period and risk context. Observations cover public product documentation, because an authenticated project was not needed. [QuantConnect Results](https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/results) | One result summary aligned to the cumulative chart. Use the ledger for individual executions, not the landing page. |
| Carbon DataTable Storybook | The example renders a narrow toolbar directly above aligned records, with recognizable search and row actions. [Carbon story](https://react.carbondesignsystem.com/iframe.html?id=components-datatable-toolbar--default) | Filter against a consistent board or experiment population. Use native responsive controls and local row detail. |

## Feature relocation and constraints

| Existing capability | Product destination | Engineering constraints |
| --- | --- | --- |
| Dashboard rank, filters, exact alternatives, Follow | **Markets** and **Watchlist** | Preserve applied sort, filters, board version and exact selection across detail and return. Preserve quote time and liquidity expiry separately from board build. |
| Quote inspection, “To win”, evidence, T−10 | **Markets → quote**, linked **Games** and **Administration** | Include a named reference and posted / after-fee / fair / net EV comparison on the board. Use selected book, paired odds, time, stake basis and modeled cashflows in the detail. Keep technical trace deep links. |
| Data Upcoming, Market history, scores | **Games** with upcoming/completed views, game detail and scoped history | History shows genuine observations; failures remain visible as availability context and trace evidence. Retain bookmarks that identify a game, market, capture or revision. |
| Experiments paper trades, campaign picker, game review, management | **Experiments → Results / Analysis / Paper Trade Ledger / Games / Compare / Configuration** | Preserve immutable recorded assumptions; identify genuinely unmatched or missing data, kept grades and decision status. Paper outcomes remain distinctly labeled. |
| Data diagnostics, tables, receipts, scheduled job traces | **Settings → Administration** | Organize by operating task. Existing authorization must guard routes and reads directly. Deep-link with selected context from the relevant product record. |
| Collector controls, status, scroll-theme preference | **Settings and Administration** | Preserve existing Stop, pause, hold and quota semantics. Show degraded product availability locally with concise text. |

### Workflow acceptance

- From Markets, identify posted, effective and fair odds, net EV and the named reference without opening detail. Open the exact observation, compare both sides across available books and verify stakes and fees. Return to the same filtered board. See an explicit state for missing reference, unknown or expired size and saved prices.
- From Games, search a team or matchup, open the exact event, see its scheduled start or final, compare moneyline, spread and total, and open a retained price or explicitly unavailable history. Follow the event without provider collection from a screen.
- From Experiments, read the purpose, rules and observation count, compare actual and expected P&L and ROI for identical settled trades, inspect the cumulative series and open the specific ledger trade. Navigate to game participation, statistical interpretation and comparisons with identifiable populations.
- From Settings, find source usage, storage, failed collection and original administrative evidence using authorized routes. A product user sees consequential missing or stale data in context.

## Review prompts

| Pattern to challenge | Test based on the task |
| --- | --- |
| Card nesting, identical grids, huge KPIs, useless borders/radii, isolated badges and generic dashboards | Read actual and expected in one glance. Group paired values in the same row or scale. Add containers only when they distinguish scope or interaction. |
| Glows, glass, gradients, decorative icons, shadows, pills and animation | Tie emphasis to currently selected context, actionable data condition or keyboard focus. Default to static surfaces so the same number reads consistently. |
| Tiny metadata, repetitive prose, oversize page titles and spacious rows | Check the complete first quote and its named source on a 390px viewport. Keep timestamps and source labels readable. Remove nearby copy that restates a label. |
| Chart ornament, unlabelled sparklines and arbitrary confidence | Name the analytical question, units, comparison population and evidence class. Supply data values and show meaningful uncertainty only when supported. |
| Modals, squeezed desktop layouts and mobile-only hidden context | Use a detail view or a true mobile list with direct navigation. Verify keyboard reachability, return to position, and task flow at 320px through 1440px. |
| Off-screen operational detail leaking into ordinary usage | Ensure a stale quote and a missing grade stay visible where used. Move raw status, source payload and storage reason into a linked diagnostic route. |

### Design audit tooling

Impeccable is Apache-2.0. Its documented detector supports local files, rendered URLs and machine-readable output. The launcher can obtain a platform binary at runtime, and the package publishes frequently. Browser and installer paths have different permissions from static source review. The design research used the public catalog and existing Playwright. No package, hooks or connected URL scanner were run. A future evaluation can pin and review the detector, exercise it on the isolated disposable prototype with network disabled, and compare findings with deterministic route tests before adding any release check. [Repository](https://github.com/pbakaus/impeccable) · [CLI details](https://github.com/pbakaus/impeccable/blob/main/README.npm.md)
