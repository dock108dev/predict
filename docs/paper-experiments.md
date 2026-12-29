# Paper portfolios and backtests

See the [Markets paper experiment](markets-experiment.md) for positive opportunities, independent checks and purchase-range coverage.

Open **Experiments → Earlier campaigns** (or `/experiments?view=results`)
to see committed T−10 paper tickets and their sporting
grades. The ledger compares realized and expected P&L for the same graded
tickets. Data retains protected checkpoints and original responses. Existing
saved report and export URLs can reopen the exact published version.

## Removing a retired experiment from the workspace

Stopping a study preserves its reports. To remove a retired experiment from
Experiments, an operator can archive the parent once every variant has passed
its recorded cutoff. This operation supports standalone prospective studies.
It rejects revision chains and studies with scheduled replay days. Verify the exact parent ID, pending work and any open
orders during maintenance. Insert that ID into
`public.paper_campaign_archive(campaign_id)` with the database owner role.
Archive entries are immutable. Migration 164 creates an empty registry.
It never chooses experiments to remove.

The picker, ledger, game decisions and archived links use
`public.visible_paper_campaign`. Administration retains the saved execution
controls and shows archived configurations without a conversion link.
Order reconciliation, exposure, provider allowance and Stop history still
use the original records. Archiving does not settle an order, delete evidence,
change capture settings or start another run. The Dashboard works with an
empty experiment list.

## Win $25 official liquidity

The live after-fees campaign reads committed Dashboard offers from T−10 until
kickoff and records one outcome per campaign and occurrence. It requires a
verified full-game main line, unrounded EV strictly above 3% after fees,
American odds from −300 to +300, and enough quantity at the posted ask to win
at least $25 net. The campaign selects at most one side and one total per game.
When a retained final arrives, the grader settles the modeled outcome from the
saved ticket terms and the matching score. The legacy short-window campaign
uses its recorded pre-fee threshold and sizing rules.

Open a game's **T−10 trail** to see any in-window screening, exclusion counts,
and the terminal decision. A closing pass after kickoff can follow a recorded
assessment with zero qualifiers. The SportsGameOdds protected capture has its
own T−9 deadline and outcome. The paper worker can use eligible committed
offers when that capture failed.

The collector checks postgame results across the configured leagues. When
storage admits new results, it gives a recent outcome refused before its first
dispatch one recovery slot through the ordinary request lane. Saved paper
tickets take priority. The original refusal stays recorded, the window is
limited to the previous seven days, and the same source, quota, protected
capture and storage checks govern the recovery. A paid attempt and an
existing result are ineligible for this recovery.

A live experiment registers its kickoff date range with the collector. Existing
dated replay rows and result versions remain available as historical evidence.
The hosted app no longer schedules replay jobs or builds historical reports.
If grading ended with an unfinished generation, the saved version and its
exports remain available under their original identities.

## Novig final-ten-minutes price audit

The **Price audit** in decision detail retains the exact Novig ask, quantity,
revision, fees and both reference sportsbook quotes. An independent collector
read compares the current Novig head for the same occurrence and outcome with
the saved decision. The updated model uses the original fair probability. If
the current book still qualifies, the result describes a simulated fill.
After kickoff, a withdrawal or a reschedule, the audit records why it could
no longer confirm that quote. A resting post-only intent retains unknown fill
and queue status when the observed book has no evidence of execution.

The direct sportsbook worker samples the Win $25 baseline. It requires an
exact retained event or market URL for the named reference and a reviewed
profile for that sportsbook and market family. It records a gap when either
is missing, the source is paused or unavailable, or the capture is late.
The pairing clock starts when Predict observed its decision quote. The
default tolerance is 30 seconds. Both observations must precede the
earliest recorded kickoff. After the event is independently verified, the
audit uses the shared 15-minute schedule tolerance and shows both kickoff
times and their difference. A signed-line change still prevents reference EV
recalculation. Earlier schedule gaps with a saved pair and screenshot are
recalculated when the audit opens, preserving the original captured record.
The audit also retains the source clocks of both original sportsbook prices
and their skews from the capture.

The collector's existing `PREDICT_SECRET_DIRECTORY` accepts the following
configuration files with owner-only permissions:

- Set `firecrawl_public` to `true` in `paper-price-audit.json` to use the
  keyless API for the reviewed DraftKings, FanDuel and Caesars event pages.
  The worker uses the original selected sportsbook, one request claim per
  baseline decision and the original 30-second pairing tolerance. It keeps
  the sportsbook's reported kickoff, line and screenshot when the linked
  event is verified but a kickoff or line differs. Only captures that pass
  the comparison checks produce a reference EV. A configured profile for the book and
  market takes precedence over the public page reader.
- `paper-price-audit.json` contains optional `pairing_tolerance_seconds`,
  `firecrawl_request_limit` for the authorized total request allowance,
  `firecrawl_screenshot_host` for the account's reviewed screenshot asset
  host, and `profiles` keyed by sportsbook and market family. Each profile
  sets `method` to `firecrawl` or `playwright`, the exact
  `full_game_market_label` and the two canonical `sides` in page order.
  Its `selectors` maps each field to a verified CSS `selector` and optional
  `output` of `text` or `@attribute`. Required fields are `home`, `away`,
  `kickoff_at` (a timezone-qualified ISO timestamp), `market_label`,
  `first_price` and `second_price`. Spread and total profiles also need
  `first_line` and `second_line`. Each selector must identify one value on
  the rendered event page. Playwright also needs a `screenshot_selector`
  for the visible market or order-slip preview that contains no account
  or personal details.
- `firecrawl-price-audit` contains the dedicated Firecrawl key for public
  event pages. The worker requests an uncached page with `maxAge: 0`, saves
  the matching image in Predict and records the request claim before
  dispatch. Zero configured allowance means zero key-authenticated calls.
- `paper-audit-browser-<sportsbook>.json` contains the authorized Playwright
  browser storage state for that sportsbook. The runner needs Playwright
  and Chromium. It reads an exact event or order-slip preview URL and
  captures the reviewed visible element.

The paid request claim survives a collector restart. Figure and pair
evidence remain available after the working quotes expire.

### Novig week report

Open [Experiments · Novig paper week](https://predict.dock108.dev/experiments?view=novig-week) for
the live summary. **Export report and original inputs** includes the frozen
ticket economics, grade identities, assessment trails, original reference
pairs, and independent comparisons. The report stops accepting decisions at
the saved expiry or Stop cutoff. Later matching grades can still populate the
financial rows. The report performs no source requests or writes.

Coverage counts a game once per variant once its window becomes due. The
denominator is the retained schedule, decision or assessment trail, and
announced open windows. The working slate supplies the announced open and
future windows. A decision-complete game has a terminal record in each of
the three variants, including passes and recorded post-only intents.
The retained slate can omit games that never reached Predict. Offer and
target-size counts use the latest eligible assessment of each game and window
start. Multiple frozen schedule IDs at the same start contribute one
assessment. The export includes its exact schedule ID, the total trail rows
for the window and the earliest retained current-authority qualification.
A confirmed miss requires a closed, non-invalidated window with that
qualifying witness and no recorded trade or intent for the variant's game.

Expected and paper P&L use the same priced and graded tickets. The paired
taker view also requires both variants to have used the same contract on the
same occurrence and to have matching grades. The proposed post-only
commitment and recorded queue and fill states appear separately.

The independent reference comparison reuses a Win $25 capture for Win $5
only when its frozen Novig contract, occurrence and named sportsbook agree
and the comparison passes the exact market and quote clock checks again.
One capture can support two variant comparisons. Select the original audit
from the ledger or use the capture's campaign and ticket identities in the
export to reopen its retained screenshot. BetMGM New Jersey remains
unavailable. Its affected count covers retained selected occurrences where
BetMGM was the named reference and no eligible direct comparison was saved.

## Offline backtests

From a repository checkout against a disposable database restored from retained
evidence, run `python -m offline.paper.mens_d1 --database prediction_arb_rehearsal --date 2026-11-23`.
The replay retains its definition and evidence identities. Repeating the same
inputs reopens the existing run. Modified inputs create a separate run.

## Retrospective raw-response recovery

The November 24 opportunity-recording closeout can supplement the original
November 23 pilot with retained original responses whose dispatch and receipt
were inside the recorded T−10 window. This is a separate definition and saved
run. It never changes a failed task into a successful capture or borrows initial
or later prices. Recovery chooses the last eligible response before computing
EV, without selecting responses by their profitability.

`python -m offline.paper.recovery --database prediction_arb_rehearsal --date 2026-11-23` previews admission and counts
without writes. Add `--commit` to append reconstructed evidence, a separate
definition and both portfolios. Repeating identical evidence reopens the saved
run. The reconstruction uses the original response's prices and reference quotes
with an explicit $0-fee replay assumption, rather than today's prices, fee
settings or results. The UI separates original frozen captures from later
reconstructions and exposes receipt and reconstruction clocks. These calculations
do not establish that positive EV was displayed or saved at T−10. All ticket
results remain unresolved in this opportunity-only record; result integration is
deferred. Missing/untracked games and incomplete source markets remain gaps.
An unchanged saved recovery run reopens through its source identities without
decoding the full quote population again. This shortcut requires terminal tasks,
deferred results and unchanged game membership, schedule, checkpoint pointers,
capture states and attempt records; a changed source or definition is replayed.

## Legacy selection and sizing

Only a valid frozen late checkpoint qualifies. The existing collector targets
T−10 with a T−10 through T−9 engineering window. Missed, refused, corrected-baseline
aliases and superseded schedules never borrow an early capture. Early-positive
case retention does not restrict the paper population. Inspect capture coverage
and exclusions before interpreting day totals; untracked games remain unknown.

Use unrounded screening EV ≥ 1/25. Preserve the captured probability policy and
fee mode, including the explicitly labeled zero-fee assumption when selected.
Size at one quarter Kelly against a fixed $10,000 reference bankroll, with no
aggregate budget cap and no intraday compounding. In the simple zero-fee binary
case, commitment = $2,500 × EV / net winning odds. A −110 offer at 4% EV commits
$110; +300 commits $33.33 and +3000 $3.33 after rounding down to cents.

The amount is repriced through the existing calculation owner using the captured
fee inputs. Quantity increments, entry fees, reserves and settlement cashflows
therefore apply at the modeled amount. Recompute Kelly with the sized cashflows,
converge conservatively across rounding boundaries, and reject below-threshold
or unsupported results. Unlimited size at the recorded posted price is an
explicit paper assumption; this is not an execution/depth test.

**Best venue** selects the highest sized EV per exact event, market, period,
side, line and settlement/scoring terms, dropping only delivery and venue
identity. Ties use stable venue/ID ordering. **All venues** retains each qualifying
venue once. Different alternate lines remain separate and correlated. Conflicting
duplicate observations are excluded, not silently chosen. The portfolios are
alternative scenarios; adding their turnover does not measure one bankroll.

## Results and exports

The run leads with coverage and assumption limits. Each alternative shows
turnover, peak overlapping cash commitment, unresolved exposure, and commitments
per venue and game. Expected profit and modeled P/L use the same set of resolved
tickets. Decisive full-game sporting
results can model ticket profit/loss from its sized net receipts. Result knowledge
time controls modeled cash release. Missing results, pushes, cancellations,
unsupported settlement and changed schedules remain unresolved; no venue
settlement is inferred. Resolved-only P/L is labeled separately from outstanding
tickets, and is not an estimate of strategy profitability from a single day.

Full-game NHL spreads and totals for Novig and Polymarket US use verified
SportsGameOdds period results for modeled grades. A shootout adds one goal
to the winner's official score. The report preserves the separate shootout
tally and a link to the retained original response.

Open a ticket to see the frozen price, probability, modeled commitment and
sporting result. **Export evidence** retains the exact offer witness, sized
calculation and checkpoint identity for the saved run. The passive legacy report
remains revision bound; its export asks for a fresh read if the projected
evidence changes.

## Latest odds pull

**Data → Odds pulls** opens the newest covering acquisition attempt for the
selected NCAAB game day. Select an individual retained pull to inspect or export
its receipts and original snapshot. Positive, zero, negative and unavailable
observations remain visible. Exact EV requires accepted receipts from the same
pull. A newer failed attempt displays its own failure. Preview commitments apply
the baseline ≥4% rules, and only frozen checkpoints can qualify for a saved
paper replay.

Endpoints are passive GETs: `/api/research/paper?date=2026-11-23` and
`/api/research/paper/latest?date=2026-11-23`. Export adds `export=1&revision=HASH`
to the first endpoint. For a terminal odds pull, add `pull=ID&export=1` to the
second endpoint. Both use repeatable-read, read-only SQL. Workspace mutations
register paper analysis versions and save runs over retained inputs.
