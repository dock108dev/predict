# Predict design system

Predict is a research workspace for comparing recorded odds and studying paper trades. The workspace gives the user a scan path through a shared market comparison, a game and its paper trading evidence. Selected values carry their source or comparison population. Read the [design alternatives](docs/design/decisions.md) and [independent review](docs/design/reviews.md) for the selection evidence and screenshots.

## Visual and layout rules

- Use IBM Plex Sans from the packaged font, with a system fallback. Keep headings proportional to the task, use weight for selected measures, and use tabular figures on prices, percentages, stakes and sample counts.
- Use solid, cool-neutral surfaces and steel blue for links, primary actions and active navigation. For hovered or selected market rows, use a thin steel-blue outline and a 20% steel-blue tint over the reading surface. Use the same tint for hovered navigation and secondary controls. Keep green, red and amber for financial and status meanings. `decision-workspace.css` owns the shared tokens, and the `--p-*` aliases support retained components.
- Ease into hover states briefly. Respect reduced motion and give focused controls a distinct keyboard outline in both themes.
- Use major spacing of 12, 24 and 48 CSS pixels and 4 or 8 pixels for related labels. A horizontal rule separates cohorts or sections. Use 8-pixel corners and 44-pixel targets for standard fields and actions. Give fields a quiet neutral fill, use solid blue for the main action in each form, and keep utility actions quieter. Use the shared search icon and select chevron. Keep semantic controls, native select pickers, and the system appearance in forced-color mode.
- The shell carries Markets, Games, Paper Trading and Admin. Show navigation inline on desktop. On narrow screens use a full-width navigation line and keep market metrics readable in the row. Collection material to interpretation stays reachable in the header. Operational evidence and controls belong under Admin. Theme and time zone live in compact Preferences; the shared fee assumption stays with calculation controls.
- Paper Trading uses six local tabs. At 800 CSS pixels and below they wrap into two rows. Offers, Audit, Decisions and Trades share one list grouped by game occurrence and one reading pane. At narrow widths the pane replaces the list until the named return action or Back. Preserve clear selection and focus indicators. The main workspace width is capped at 1440 CSS pixels.
- Keep headings, rows, summaries, links and buttons semantic. Hover offers a redundant cue. Target 44 CSS pixels for important touch actions, use a clear focus outline, and avoid sole reliance on color. Verify visible actions and contrast in both supported themes.

## Markets and Paper Trading

- Open `/paper-trading` from navigation or a selected Markets offer. Keep Offers, Audit, Decisions, Trades, Results and Settings available when empty, stopped or blocked. Never add a study identifier or launch choice. Keep exact quote selection, dates, filters and return focus.
- Put simulation, owner state, collection, worker and the time checked above the views. Show the specific block and link to Admin → Preferences. Keep targeted Stop and Enable there only. A stale read must say what is unknown. Enable explains credit use and future rules. Live remains separate.
- Show UTC date bounds on history. Keep daily results across periods separate from earlier policies. Route exact archived evidence, persistent delivery gaps, replay exports and technical identifiers to Admin → Support. Keep owner controls out of archived records.
- Open Offers on eligible revisions and Audit on all recorded positives. Distinguish routine screening from a failed execution. Label ordinary corroboration separately from independent checks, qualification and execution. In the offer list align observed and checked EV on desktop and retain both labels at phone widths.

- Align Posted, After fees, Fair and Net EV in a single comparison strip. Show the selected sportsbook beside fair odds. Associate every modeled after-fee number with its sizing assumption and make the original observed price reachable. Use the actual observation clock for quote age and label any separate board build clock.
- Prefer a single reading pane for detailed investigation. Keep the original row or a back link reachable and restore its position and focus. Make the two original sportsbook sides and selection policy reviewable in-place. Retain exact evidence locations in the admin links.
- In Results, use a paired actual, expected and difference table. Show the comparable sample and stake denominator with the measures. Give outcome counts, unique game counts, and gaps in participation their own groups. Use the existing ledger for individual decisions and evidence.
- Use concise filtering with labeled controls and a reachable Apply action. Keep filters in the URL where possible. Keep first-load, empty, partial, stale and error states differentiated. Loading status describes the data being read. Empty states tell the user whether the scope returned nothing or required coverage is missing.
- Use American odds with a signed integer for comparison. Lead with Novig’s two-decimal gross payout multiplier (for example, `1.18x`) on venue quotes. Store exact fractions and decimal strings with source evidence. Display two decimal places for currency and percentage rates and use percentage points for a difference of rates. Explain an absent set of measures once. Mark isolated gaps with an accessible dash. Show “0” only when the data supports it. In the offer summary, show an em dash for ratios when there are zero offers to check. Label date and time bases based on source or user preference.

### Price and outcome details

- Keep status and dates separate from the selected history. Give every attempt its own keyboard target. Preserve the selected revision and observation through a refresh, even when the page changes. State when a filter or a new cutoff prevents an exact return.
- Lead with the outcome and deciding threshold. Align labels with values inside the component, including inside a narrow dialog on desktop. Keep one short reason per unpriced line. Do not repeat empty price grids.
- Show both same-book sides with their signed lines. Separate the no-vig estimate from posted odds, after-fee odds and modeled EV. Keep a changed reply separate from the original. Use **Fair odds** for the calculation and competing pairs, **Trade details** for the actual simulated order, and **Timeline** for event clocks and the exact Support link.
- Preserve technical identifiers in labeled Support disclosures. Use UTC for paper history and preserve fractional seconds for event order. A healthy worker alone cannot establish readiness. Show delivery, capacity and recovery in Status details.

## Charts

Use a cumulative chart for two or more comparable paper fills. For one fill, show the receipt and paired table. For zero, identify the missing population. Title the measure and provide currency units, an actual/expected distinction by line style and text, and exact values through keyboard-accessible inspection. Use sequence labels for observed groups, show genuine observed price points, and preserve missing intervals. Give any modeled results a named interval and population, with assumptions beside the result. Calibrate chart contrast in both themes. A short table is appropriate when it supports the comparison directly.

## Review

Review the populated and sparse cases at narrow phone, foldable, tablet and desktop widths. Check keyboard entry and return, native form controls, visible focus, status changes, and the interpretation of unavailable values. Use the funded or statistical evidence specific to the displayed population. The [review register](docs/design/reviews.md) records issues, changes and evidence across revisions.
