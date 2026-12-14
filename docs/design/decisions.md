# Design alternatives

The interactive [design alternatives](alternatives/index.html) can be opened directly in a browser. Choose the direction in the prototype toolbar and navigate from Markets to the Tampa Bay–St. Louis observation, to Experiments and to Paper Trade Ledger. The prototype uses illustrative data with the same quotes, books and nine paper trades in each direction. One paper trade is pending. All cumulative P&L values derive from the eight settled examples. Production pages read stored sources.

| Direction | Market browsing and detail | Results and ledger | Navigation trade-off |
| --- | --- | --- | --- |
| Financial terminal | Filter rail, compact quote grid and simultaneous instrument inspector on wide desktops. On narrower screens selected detail comes first with the list below. References and cashflows expand within the inspector. | Cumulative series leads beside a compact results blotter. Selecting a trade keeps the ledger alongside its calculation at wide widths. | A persistent desktop workspace retains scan position. Several simultaneous panels increase scanning effort where a user wants one answer, and narrower widths compress reference columns. Mobile uses a Sections toggle. |
| Research workspace | Single-plane aligned market board. A full-width observation view provides primary prices above two-sided sportsbook references and stake, with links to jump between sections. The phone list restacks each observation with inline metric labels. | Matched actual and expected results sit above the cumulative chart. Study navigation is local and visible, and the ledger opens a dedicated calculation view. | The same primary nav links remain visible on phone; study navigation moves from rail to local tabs. Whole-page detail favors reference comprehension. Restoring filter and scroll state on return is important. |
| Editorial analysis | Market session and filter sit in an editorial side note beside stacked quote observations. A quote opens as an analysis page with a separate price synopsis and references. | A findings sidebar and chart lead, with the matched results table below the chart. A trade is a reading view within the study section. | Good emphasis for a detailed read. Rank-to-rank comparison is slower because each quote repeats a mini definition list. Mobile uses a Sections toggle. |

## Design research recommendation

Choose the research workspace pending the independent rendered review. On the primary price workflow it preserves numeric alignment without a permanent inspector. The experiment summary directly compares two values with one population, then supports the shape of the deviation with a chart. Tables and normal-flow sections fit the existing HTML and JavaScript stack. A desktop chart-led results view or a permanent inspector can use more viewport area for long sessions, at the cost of a different reading order and increased complexity at tablet widths.

Prototype validation exercises market details and reference selection, matched results, ledger navigation and filtering, keyboard opening of paper trades, and responsive reflow. It cannot establish actual product data accuracy, browser-back restoration, real-device accessibility or production performance. The production logic and independent critique have separate acceptance evidence.

### Rendered examples

- Financial terminal [desktop order list and inspector](alternatives/screens/terminal-detail-stl-1440.png)
- Research workspace [desktop market comparison](alternatives/screens/research-markets-1440.png), [phone fair-odds detail](alternatives/screens/research-detail-stl-390.png), [desktop results](alternatives/screens/research-results-1440.png), [phone ledger](alternatives/screens/research-ledger-390.png)
- Editorial analysis [desktop chart and findings](alternatives/screens/editorial-results-1440.png)

Chromium checked all 105 route and viewport combinations across 320, 390, 540, 720, 768, 1024 and 1440 CSS pixels. It verified the pending outcome filter and keyboard entry into trade detail in all 21 direction and viewport combinations. The first pass detected an editorial market table overflow at 720px. Moving the price block below the quote title at compact tablet widths resolved the page overflow in the repeated run.
