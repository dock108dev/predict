# Independent design review

## Prototype selection

The Research Workspace is the strongest basis for Predict. It aligns posted, after-fee and fair odds with net EV on desktop, then repeats those labels beside each phone observation. Opening an observation gives the sportsbook comparison enough width to show both sides. Results keeps actual and expected P&L and ROI adjacent before the cumulative chart. This ordering gives the user an answer before asking them to interpret a series.

The review exercised the same six populated or unavailable routes in all three designs at 320, 390, 540, 768 and 1440 CSS pixels, for 90 rendered route and viewport combinations. Chromium reported no document-level horizontal overflow. Each of the 15 direction and viewport combinations also exercised the NHL filter, keyboard activation of the St. Louis observation, and browser Back. The pass included a lower-row Back case at 320px and touch toggling of the alternative mobile menus. The data are illustrative. This review establishes interaction and presentation findings for the prototypes.

| Direction | Observed trade-off |
| --- | --- |
| Research Workspace | At 320px the first complete market carries all four prices, FanDuel, and the observed size and age. The selected book and both original sides fit at 540px. The summary table begins at y=402 on a 390px fixture viewport and y=324 at 1440px. The study navigation and amount labels remain accessible before the chart. [Phone reference detail](alternatives/screens/research-detail-stl-390.png) · [Desktop results](alternatives/screens/research-results-1440.png) |
| Financial terminal | The permanent inspector is useful when switching quickly among desktop observations. It repeats the selected row’s four metrics and leaves Stake and payout collapsed. At 390px the actual/expected summary table starts at y=810 after the chart. [Desktop selected quote](alternatives/screens/terminal-detail-stl-1440.png) |
| Editorial analysis | Explaining a longer research story is easier with a dedicated narrative region. The long heading, sidebar and chart push the exact amount rows below y=900 on desktop and below y=1000 at 390px. The standalone market summaries are credible individually but reduce alignment across rows at narrower widths. [Desktop results](alternatives/screens/editorial-results-1440.png) |

### Findings to carry into implementation

| Severity | Route and evidence | User impact | Correction and retest |
| --- | --- | --- | --- |
| High | Research `#markets → #detail/ott → Back` at 320px. The NHL filter survived, while scroll position went from 306 to 0 and focus landed on the main container. All 15 simpler Back cases lost originating row focus. | A user inspecting several quotes loses their place. Keyboard navigation restarts well before the selected observation. | Retain the active filter and originating row. On return, restore its focus and visible position. Retest with a long result set, persisted filters and an observation that disappears during refresh. |
| High | All three `#markets` variants show +3.42% before +15.19% in the sample. Editorial copy promises a net EV rank. The two values appear in the same rendered column. [Desktop market comparison](alternatives/screens/research-markets-1440.png) | A user presuming the leading row is the highest available EV reads the ordering incorrectly. | Render the sort that the data actually applied, preserve its direction and compare on unrounded values. Verify with different precision, both signs and an unavailable quote. |
| Medium | Research `#detail/stl` at 540px shows FanDuel and DraftKings rounded to +109, with separate win probabilities of 47.83% and 47.94%. The section shows one observation time for the entire comparison. [Phone reference detail](alternatives/screens/research-detail-stl-390.png) | The selected source can look arbitrary when American odds tie after rounding. One shared time implies all references were observed together. | Keep the selection rule and more precise fair chance alongside rounded odds. Display source-specific times when those differ or are missing. Keep venue and snapshot time distinct. |
| Medium | Research `#results` calls the eight settled sample “preliminary” without an evidence rule. The y-axis has dollar labels and the chart values are keyboard reachable, but the judgment can still sound inferential. [Desktop results](alternatives/screens/research-results-1440.png) | The user may infer that the size itself establishes the strength of evidence. | Surface the matched population and model availability. Use a deterministic statement tied to a supported comparison, interval or insufficiency reason. |
| Medium | Research `#markets` at 320px has no page overflow in the sample, but the table content extends 4px beyond its own box. The missing-reference label can consume more space than the number. The study fixture has only two tabs. | Longer sportsbook names, all six study links or larger type can degrade the four-price row, navigation and touch targets. | Make the price columns shrink and wrap, with a second row when necessary. Test six real study links and a long campaign label at 320px and with enlarged text. |
| Medium | Research `#ledger` at 320px shows posted, fair, stake and P&L. The pending trade’s evidence opens by keyboard, but its illustrative detail does not expose exact receipts, input odds, fees or the decision-to-settlement record. [Phone ledger](alternatives/screens/research-ledger-390.png) | The reader can see the outcome state but cannot reconstruct the historical estimate from the display. | Keep the ledger scan compact. In each trade detail expose original two-sided reference inputs, decision-time probabilities, recorded cash amounts and an exact source link. Indicate when an original input is unavailable. |
| Low | Terminal and Editorial `#markets` at 320px render Sections with `aria-expanded=false` while the links are visible. Tapping toggles the attribute without changing visibility. | The control offers no action and reports a different disclosure state from the screen. | Retain visible primary navigation from the research direction. If a disclosure is used later, couple accessible state and actual link visibility. |

The remaining independent review work requires the functioning app after integration. Cycle one should include populated and unavailable market data, actual experiment results and ledger links, dark theme, enlarged text and narrow reflow. Cycle two should retest the findings against the same tasks, then assess the assignment’s weighted scorecard. This first pass makes no claim about live data, installed accessibility or owner acceptance.

## Integrated cycle 1

The local read-only review instance served the current app assets over stored market, game and ledger observations. It contained 47 comparable settlements. Chromium rendered Markets, Games, Results, Analysis, Ledger, Watchlist, Settings and Administration at 320, 390, 540, 768 and 1440 CSS pixels, with both themes. Across the 80 normal-text renders, document width stayed within the viewport and no page JavaScript errors were reported. This does not establish reflow inside every container. Captures from this review are under `.local/predict-redesign/independent-cycle-1`. Some API responses deliberately came from the read-only replay rather than the installed runtime.

| Severity | Route and evidence | User impact | Correction and status |
| --- | --- | --- | --- |
| High | Results at 320px initially put its 608px table in a 296px scroll region. The clipped amount cells showed labels without the actual and expected values in `light-320-results.png`. Five Analysis tables shared the legacy minimum width. | The central comparison was invisible on a phone without sideways interaction. A body-width check missed it. | Remove the inherited card layout and minimum width for study comparison tables. Retest amounts in the first viewport at 320px, then confirm long comparison labels still fit. |
| High | At 320px, enlarging root text from 16px to 32px caused document width of 550px on Markets, Games, Results and Ledger. Markets content extended to 414px. Navigation concatenated and Refresh clipped in `light-320-markets-enlarged.png`. Both themes reproduced it. | Larger text made the main nav and actions inaccessible without horizontal scrolling. | Let navigation wrap gracefully based on content width and stack heading actions. Make the numeric comparison wrap at enlarged widths and keep all values reachable. Retest with the same text probe and actual browser zoom where available. |
| High | Ledger on all three exercised widths showed “Modeled expected profit: Unavailable” for a pending trade and calculated an expectation to six decimal places from retained inputs in the very same open detail. `light-320-trade.png` retains the reproduction. | A pending result appeared to invalidate the expectation, even though the original expectation can be reproduced. | Render the decision-time modeled profit from the retained terms when defensible, and give any grade-only evidence a specific label. |
| Medium | At 320px, the reference table itself fit 296px, but broke “DraftKings” and “the recorded value” within the word or number in `light-320-references.png`. The two price times repeat when identical. | Exact comparison requires piecing together the sportsbook and fair chance. | Give the book and price pair adequate width or stack the supporting time and probability below each book. Collapse identical timestamps where the source supports it. |
| Medium | Games detail exposed “Cannot read properties of undefined (reading 'length')” when the review API supplied a list-shaped response to a detail request. The same link showed this at 320, 540 and 1440px. | A malformed or incomplete response displays implementation text, without telling the user which game or prices could not be loaded. | Verify detail against the installed native Game contract. For rejected payloads, keep the retry and use an authored status. The fixture’s missing game detail is a coverage limit rather than proof of a production data failure. |
| Medium | The 390px Ledger starts its first settled-history row after the campaign selector, six tabs, export action and five optional selectors. `light-390-ledger.png` shows the row entering at y=751. | Daily ledger scanning needs a full swipe before the first trade numbers are visible. | Consider a compact filter disclosure with a summary of applied settings. The existing filter control content and route state should remain keyboard reachable. |

Keyboard opening and Escape restored exact row focus and the same scroll position at 320px and 540px. The stored reference comparison opened with both original sides, the selected book, an alternative and source-specific times. The replay adapter originally searched the wrong payload level for book evidence. After that correction it displayed provenance for exact matching records. Older captured rows without a match kept the unavailable label.

Results matched the retained ledger’s actual and expected P&L and used their shared comparable stake. The keyboard chart inspector stepped to the previous accumulation point. Date grouping preserved the terminal totals at 320, 540 and 1440px. The chart uses both line colors and styles. Sampled active navigation contrast was 7.28:1 in light and 10.25:1 in dark. Sampled results text, filters and game EV text also exceeded 4.5:1 in both themes. These selective checks do not represent exhaustive conformance.

Saving a retained observation populated Watchlist. Its bookmark navigated to the relevant retained evidence route. The read-only fixture does not provide every retained-history, comparison or operations API, and its quote sizing POST is refused. Those operations, actual scheduled games, and the Settings status response remain outside this evidence. No acquisition, accounting or collection controls were exercised.

### Scorecard at first capture

| Owner criterion | Score | Observed basis |
| --- | ---: | --- |
| Information hierarchy | 12/15 | The selected campaign and desktop comparison precede the chart. Phone clipping hides the core numeric evidence in the first capture. |
| Functional usability | 11/15 | Market position, reference inspection, save and keyboard chart work. Game-detail error and inconsistent pending expectation remain. |
| Information density | 8/10 | Desktop quote and ledger scan are compact. Phone ledger pushes the first numbers below its filters. |
| Visual coherence and craftsmanship | 9/10 | Shared workspace palette, strong dividing rules, consistent restrained headings and complete dark coverage in the exercised screens. The smallest reference table breaks names. |
| Statistical and numerical clarity | 8/10 | Paired values and an explicit 47-trade denominator are visible on desktop. Pending expected profit contradicts the reproduced value. |
| Responsive layout | 7/10 | No document overflow at five normal widths. Critical study values clip within their own table, and enlarged type creates document overflow. |
| Product-specific identity | 8/10 | Market comparison, recorded state, two-sided provenance and research rails are recognizably Predict. |
| Accessibility | 7/10 | Targeted keyboard, names, selection and contrast pass. Enlarged text obscures shared destinations. |
| Navigation and discoverability | 4/5 | Main areas, study routes and dedicated Administration are visible at normal text sizes. |
| Absence of unnecessary noise | 4/5 | Main views mostly use actionable labels. Repeated source-time strings and the oversized phone ledger toolbar dilute that. |
| Total | 78/100 | First capture has blocking findings and is below the owner’s 85/100 readiness target. |

The second cycle should emphasize the corrected primary workflows rather than repeat the same 80 renders unchanged. Retest the visible four-value performance table and long names at normal and enlarged text, verify the pending trade’s expected profit, verify game detail or its authored failure, and confirm the market return, watchlist and chart still work.

## Integrated cycle 2

The independent retest captured normal and enlarged text in `.local/predict-redesign/independent-cycle-2`. Stored inputs and the 47-trade comparison were the same as in cycle one. The browser rendered 80 normal-text route and viewport combinations and 12 additional 200%-root-text probes. All normal-text views stayed within the document viewport and produced no page errors.

| Cycle-one finding | Evidence and disposition |
| --- | --- |
| Hidden actual/expected amounts at normal text | Resolved. At 320px the P&L row displayed actual, expected and difference values on one screen. Analysis tables also stayed in the normal-text viewport. The smallest Results header wraps “Expected” and “Difference” within words. |
| Shared enlarged-text nav and actions | Improved. At 200% root text and 320px, all five navigation destinations wrap inside the viewport and Markets, Ledger and Settings stay at 320px. Before the follow-up retest, Games still extended to 368px from Reload prices, offer EV and pagination, while Analysis extended to 362px from the Group by select. Results extended to 356px, and its 422px table left part of the difference outside a 296px scroll region. |
| Contradictory pending expected profit | Resolved. At 320, 390, 540 and 1440px, a pending ticket displayed its decision-time modeled expected profit rounded to cents. View math reproduced it from the original reference and exact cashflows. |
| Game-detail implementation exception | Resolved for the malformed-response path. Opening a game in the list-shaped replay returned “The stored response did not match this game” with Try again at all four exercised widths. This replay does not supply the requested populated game-detail response. |
| Broken narrow reference labels | The selected DraftKings and alternate Caesars pair both fit at 320px. The initial cycle-two capture still split “DraftKings” and the recorded value across lines. Compare the structured rows at normal and enlarged sizes. |
| Phone ledger density | The first trade remains below the campaign and filter controls at the reviewed phone width. The user can reach the trade and its evidence on the same page. A compact filter disclosure remains an optional refinement. |

The market return worked at all four exercised widths, including y=1303 → 1303 at 320px and y=971 → 971 at 540px, with focus back on the same quote. Opening the sportsbook comparison, saving the market and finding the retained-evidence link on Watchlist also worked. The chart inspector retained the same 47-trade endpoints and the Arrow Left action returned the exact prior 46-trade point. Comparison, populated game detail, active collection controls and the complete retained-history journey remain outside this fixture. These are distinct from the tested page failures.

Analysis gained a distribution view for recorded trades. Booked returns use the smaller set of comparable settlements. The initial distribution showed its narrower sample beside all-trade measures without identifying the population. The revised display identifies it and explains how saved cent P&L divided by exact stake can move a full loss slightly below −100%. The retest confirmed both details in both themes.

The final rendering verified that Results and Analysis reflow within 320px at both normal and enlarged text, with all displayed amounts and all five navigation destinations inside the viewport. At enlarged text the revised performance layout puts each label above its value. In both themes the four probed strings, including the recorded value and the recorded value, occupy one line each and end at x=282. The first stacked layout fit the boxes but split those strings, so the last retest measured the rendered text as well as the box. Administration and Settings also fit at 320px. Games fits at 320, 390 and 540px with enlarged text in both themes, including Reload prices, pagination and positive EV. The capture names end in `-final-200.png`.

### Final scorecard

| Owner criterion | Score | Observed basis |
| --- | ---: | --- |
| Information hierarchy | 14/15 | Actual, expected and difference lead the study with the comparison population. A phone can now see the numbers without horizontal interaction. |
| Functional usability | 13/15 | Independent verification covered quote inspection and return, Watchlist save, chart grouping and keyboard inspection, and pending trade evidence. This fixture verified game fallback rather than the populated game-detail and comparison journeys. |
| Information density | 8/10 | Markets and desktop Results balance fast reading with context. The phone ledger still places a long filter block before the trades. |
| Visual coherence and craftsmanship | 9/10 | Both themes preserve the shared table and typography system. A few narrow reference table labels wrap within words. |
| Statistical and numerical clarity | 9/10 | Paired metrics use the 47 comparable trades, pending expectation reproduces from the same inputs, and booked-return precision is explicit. |
| Responsive layout | 9/10 | Normal-text views fit five widths. The full width and numeric-string regressions pass the enlarged-text probes after the final fixes. |
| Product-specific identity | 9/10 | The market and study views consistently prioritize Predict’s posted, effective and fair prices, assumptions and retained evidence. |
| Accessibility | 9/10 | Keyboard focus and reflow regressions are closed and sampled contrast is legible in both themes. The review did not exercise a full assistive-technology matrix. |
| Navigation and discoverability | 5/5 | Primary, study and Administration destinations are visible, including the enlarged-text nav. |
| Absence of unnecessary noise | 4/5 | The main routes are selective. The ledger filter density and repeated identical time strings in reference rows remain small sources of noise. |
| Total | 89/100 | Exceeds the owner’s 85/100 bar, with every category above 70%. |

No critical or high design finding remains open on the executed journeys. The independent score applies to the reviewed interface and recorded replay. It does not substitute for populated game and comparison validation, live provider state, hosted operational controls or owner acceptance.

## Experiments decision review

These Chromium captures use the same disposable SQL report on the previous
assets (8064e199) and the integrated workspace. The collection indicator is
unavailable in this replay. Positions are the top of the first game in CSS
pixels from the top of the page at default text size.

| Viewport and theme | Before | After |
| --- | --- | --- |
| 390 × 844 light | [1,616 px](experiments/before-390.png) | [534 px](experiments/after-390.png) |
| 768 × 1024 dark | [983 px](experiments/before-768.png) | [441 px](experiments/after-768.png) |
| 1280 × 900 light | [802 px](experiments/before-1280.png) | [406 px](experiments/after-1280.png) |

An independent Codex reviewer used two local report replays without a
walkthrough. The [Main-first purchase](experiments/purchase-390.png) matched
the saved comparison. Two candidates passed. The 7.5 main at 4.17% won over
the 8.5 alternate at 11.23% under main priority. Six other games still had
open windows and 54 were observing. For the [Markets attempt](experiments/execution-390.png)
both sources confirmed one contender. The fresh execution book had
insufficient depth. The reviewer correctly identified zero fills and no
competing alternate. The labels now distinguish windows, independent sources
and mixed comparisons on the first screen.

The separate controlled report in `exercise_decision_populations` exercises
the historical example with 61 games, seven sampled in windows, nine
contenders, eight groups, three purchases and zero mixed decisions.
It tests the summary independently of the SQL report above.

At 200% text, Decisions at 320 px and Results at 960 px overflowed. Letting
the content column shrink and containing wide tables fixed both cases.
The repeat sweep covered both themes, the 959/960 rail transition, landscape
and ten views. Keyboard checks exercised game expansion, trade inspection,
dialog dismissal and Back. These are local desktop Chromium observations.
Physical Safari, installed behavior, live operation and owner acceptance
remain unverified.

## Paper Trading reviewer

These captures compare the Markets study on `8af00202` with the reviewer on the same synthetic two-line Kalshi fixture. Chromium used an 844 px viewport height, a disposable PostgreSQL 16 database and injected exchange and reference responses. The timestamps, account state and paper purchases are illustrative.

| View | Markets study | Reviewer | First offer |
| --- | --- | --- | --- |
| 390 px dark | [Before](paper/before-390.png) | [After](paper/after-390.png) | Previously below the fold, now a complete first row starting near y=696. |
| 1280 px light | [Before](paper/before-1280.png) | [After](paper/after-1280.png) | Starts near y=486, previously y=504. Observed and independently checked EV now align across outcomes. |

Additional rendered checks cover the [light phone](paper/after-light-390.png) and [dark desktop](paper/after-dark-1280.png).

The Offers view keeps search visible and moves the remaining display filters into a disclosure. Summary links lead to the evidence behind a count. Open faults cover the whole run. Settings keeps draft, preview and prospective changes separate from display filters. Stop stays available above the tabs.

An independent walkthrough exposed three misleading conclusions. A higher-EV alternate now says that a verified main took priority. Confirmed terms can still fail the economic threshold, so the comparison counts qualified contenders. A successful check and subsequent failure to fill are reported separately. The retest also found all three admission delays in a recovered incident’s offer timeline.

`PaperReviewer` in `browser_tests/test_availability_study.py` checks 320, 390, 540, 768 and 1280 px in both themes. Off, empty, populated, expanded, settings, stale and error states passed 70 document-width checks. The journey exercises keyboard activation, refresh with an expanded offer, filtered CSV reconciliation, invalid input, prospective rule application, Stop, a grade correction and retry after an HTTP error. Set `PREDICT_REVIEW_SCREENS` to a disposable output directory to capture the states. This pass leaves physical mobile Safari, assistive technology and live operation unverified.

## Paper Trading evidence review after #256

The same two-line synthetic Kalshi scenario ran in Chromium with a disposable PostgreSQL 16 database before and after this change. The baseline used the interface on `7bcf77ed`. The clock, run IDs, prices and account state are fixtures. The screenshots are 844 px tall.

| Offers | Before | After | Observation |
| --- | --- | --- | --- |
| 1280 px light | [Before](paper/review-before-1280.png) | [After](paper/review-after-1280.png) | First row still starts near y=486. Both rows fit above the two disclosures. Four repeated counts and a repeated heading are gone. |
| 390 px dark | [Before](paper/review-before-390.png) | [After](paper/review-after-390.png) | First row still starts near y=696. The separate evidence labels add about 19 px. The full row fits at this height when there are no warnings. |

With [no exchange requests available](paper/review-local-390.png), both positives pass local checks, neither has recorded sends and both are range gaps. Once capacity becomes available, both qualify independently, the main is selected and one simulated purchase is graded. Compare the [light phone](paper/review-light-390.png) and [dark desktop](paper/review-dark-1280.png). Stop remains above the tabs. Coverage warnings still take precedence over fitting an offer on the first screen.

The six summary counts remain visible. Open run faults ignore display filters. A row describes the latest matching evidence, while the counts include earlier matching revisions. A paired dispatch counts toward coverage even when there is no verdict. Only a conclusive comparison gets a checked EV in the summary. The keyboard disclosure retains the additional milestones, denominators, unknown discovery completeness, request costs and scope. Purchase-range blockers and their investigation links stay outside it.

`PaperReviewer` passed 90 document-width checks across the original five widths, both themes and nine states including deferred checks and Diagnostics. The test also exercises the disclosure by keyboard. Separate synthetic API variants retain a numeric EV after an interruption and verify that neither a one-sided dispatch nor a paired inconclusive attempt shows that value as checked. This is browser and database fixture evidence. Physical Safari, screen readers and live operation remain unverified.

## Permanent Paper Trading · #259

Disposable PostgreSQL and Chromium with synthetic Kalshi main and alternate
offers. The baseline is `ffe29088`. The same two lines survive the switch
to the dated workspace. The earlier run header and snapshot controls give
way to owner status, an explicit simulation label and a distinct red Stop.
The fixture lacks a current worker heartbeat. The warning remains visible
even with a successful historical purchase.

| View | Before | After |
| --- | --- | --- |
| Desktop, light | [1280 px](paper/permanent-before-1280.png) | [1280 px](paper/permanent-after-1280.png) |
| Phone, dark | [390 px](paper/permanent-before-390.png) | [390 px](paper/permanent-after-390.png) |

[Active earlier Markets policy](paper/legacy-active-390.png) ·
[Admin evidence lookup](paper/support-1280.png)

At 320, 390, 540, 768 and 1280 CSS pixels, both themes fit without page
overflow. On phones the five views wrap into two rows. The status and Stop
remain above the tabs. Check keyboard activation and expansion, exact
Markets detail on Back, stale cutoff rejection and a lost Stop response in
`browser_tests/test_availability_study.py`. The [owner guide](../paper-trading.md)
records why date totals can change after a correction.
