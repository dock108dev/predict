# Experiment analytics API

The app worker serves read-only analytics under the existing signed-in research workspace. The default experiment ledger and grades remain the system of record. Reads share one repeatable-read snapshot per HTTP call, with a bounded analytics work lane. No migrations, recurring jobs, provider calls, market writes or settlement updates are made for these projections.

## Routes

| GET path | Response |
| --- | --- |
| `/api/research/workspace/campaigns/{id}/analytics` | A saved campaign, Results, population coverage, three cumulative series and model analysis. |
| `/api/research/workspace/campaigns/{id}/analytics?export=1` | The same structured JSON as an attachment. |
| `/api/research/workspace/experiment-comparison?left={id}&right={id}` | Both original campaign configurations, matched-game and full summaries, individual model evidence, overlap counts and descriptive matched ROI difference. |
| `/api/research/workspace/paper-trades` | Recorded ledger pages with optional `campaign`, `page`, `search`, `league`, `venue`, `family`, `trade`, `sort` and `export=1`. A page contains up to 25 decision rows. Venue, family and ticket selectors filter the returned tickets. |

IDs are existing 64-character identities. The service rejects duplicate, extraneous or duplicate-campaign parameters. Unknown campaigns use the existing 404 contract. Response `state` is `available` or `unavailable`. An unavailable chart, numeric result or hypothesis remains absent or null and has a reason. Values carry their natural unit in the field name. `_usd` fields use decimal strings for booked currency or numerical dollars in model-only summaries. ROIs, win rates, effective sample calculations where applicable, probability and calibration bounds are numerical ratios. Dates are explicitly zoned ISO 8601 timestamps or Eastern game date strings.

## Data lineage

1. `paper_campaign` supplies the retained configured scope. The retirement cutoff, prospective start and end date determine reported experiment duration.
2. `paper_first_decision` provides each committed game occurrence. Its primary key includes campaign, game, schedule and decision target timestamp. `payload.tickets` carries frozen quote identities, exact modeled odds and cashflows, stakes, fee basis where saved, raw EV and source witnesses. Trade, verified pass, excluded and unevaluated classifications are determined from the decision plus its retained window evidence. Witnessed positive screen counts are reported separately from committed trades and complete qualifying coverage.
3. `ev_experiment_game.outcome_id` binds the current accepted result to a `paper_first_decision_grade` row through the exact campaign/game/schedule/target/outcome tuple. `grade.payload.tickets[ticket_id]` supplies grade state and stored cent-precision P&L and expectation. The grade's referenced `ev_experiment_record.recorded_at` is the timing basis for cumulative reported settlement. The reader does not regrade or recalculate earlier financial results. A grade for a superseded outcome is excluded until the replacement has a grade.
4. Existing exact frozen reference lookup can restore selected book names and two-sided math when the matching immutable native snapshot is still retained. A bounded exact-market lookup reads retained `native_trading_snapshot` entries for optional last-two-minute gross observed price movements and decision-time reference agreement. Snapshot expiry can change available market behavior evidence without changing the trade/outcome population.

## Response structure

- `version`, `calculated_at`, `campaign`, `state`, `population_id` identify the computation and current input population. The population digest identifies original inputs and matching grades. It does not identify optional historical price lookup results. The same population and model version are required to reproduce statistical results.
- `summary` includes recorded, settled, comparable, unresolved and pending trade counts, one win/loss/push/void tally per grade, unique traded and settled games, known committed stake, same-population actual and expected P&L and ROI, their deviations, average per-trade profits, win rates and max drawdown. Financial aggregates preserve exact internal addition before display rounding.
- `participation` covers retained campaign decisions. Full scheduled and eligible coverage and future pending decisions use null when the input population is not jointly retained.
- `series.trade`, `series.game` and `series.date` carry ordered cumulative actual/expected P&L and drawdown, the last underlying trade count and time. Large views retain an evenly sampled subset of up to 300 endpoints. Exact metrics still use every comparable ticket.
- `assessment` states whether a supported prediction interval contains the observed P&L.
- `analysis` contains model version, descriptive trade and game-weighted distributions, supported model and unavailable-state blocks, observed market behavior, and exploratory segments. Predictive, Bayesian and sequential limits differ in interpretation. The [methodology](../research/experiment-analysis.md) supplies their assumptions and population definitions.
- In `paper-experiment-analytics-2`, the settled trade and game-weighted return distributions use exact saved receipts for the graded outcome. A receipt must reconcile with the booked P&L at cent precision. Missing or conflicting receipts count as missing in these distributions. Results and the Ledger continue to use booked cents.
- Comparison `left` and `right` each have `campaign`, `summary` (full), `matched` (shared comparable occurrences), `participation`, `population_id` and individual `evidence` for calibration, sequential ROI and Bayesian estimates. `overlap` includes shared game and selection counts, plus shared comparable game and occurrence counts. `matched_roi_delta` is left minus right. `inference` describes the dependence limitation.

## Resource limits and reproducibility

The reader accepts 10,000 retained decisions and 4,000 tickets before returning an unavailable response. The exact same calculation applies below the limits, and the limits avoid silently presenting an incomplete universe as an experiment total. Interactive binary inference accepts up to 1,024 independent-game inputs. The market behavior read checks the most recent 512 past-start tickets with exact venue bindings and no more than 32 eligible snapshot rows per ticket. Cached statistical work is bounded to eight deterministic populations per web process. Original data is reread for the latest population identity, and version/payload changes produce a new computation. The response records the calculation time. The app's normal SQL reservations and protection rules continue to govern acquisition and settlement.
