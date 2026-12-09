# Tech lead action — T−10 data drop

This audit records the December 6 configuration. Use the current
[pregame price contract](../../data-app-runtime-contract.md#pregame-prices-and-calculations)
for live paper eligibility and the hosted runbook for diagnosis.

**Date:** December 6, 2026, confirmed read-only on production at 9:38 p.m. Eastern.
**Host:** `predict.dock108.dev` via `ssh hetzner`. No provider calls, trades, or control changes.
**Scope:** the path we already own. Accepted sportsbook price and venue quote → exact match → committed working offer → T−10 decision. Dashboard and Experiments read that same committed offer.

Do not open a second odds aggregator. Do not treat research-byte capacity, the original-body count cap, archive skips, or backup disk as the fix for these three decisions. Those stores are full, and they are not the store the decision reads.

## What to confirm

Run the checks below in a read-only `psql` session before anyone changes collector behavior. Eastern clocks. If a check does not match, stop and correct the diagnosis before coding.

**1. The decision record is empty on purpose.**

For the Eastern day, `paper_first_decision` has 60 rows: 6 `qualified_dashboard_trade`, 32 `no_nonconflicting_dashboard_trade`, 22 `dashboard_offers_unavailable`. All 22 have `payload.board.offers = 0` and none have `payload.board.observed`.

The three games:

| Game | Event | T−10 board read (ET) | Decision commit (ET) | Record |
|---|---|---|---|---|
| NC State–Tennessee | `cjIE4qtb0qNmPZ1MH5l2` | 6:50:00.360 p.m. | 6:50:00.732 p.m. | offers 0 |
| Tulsa–Missouri State | `bckHNwV7IhMJu2AfWwsN` | 6:50:00.360 p.m. | 6:50:00.731 p.m. | offers 0 |
| Vanderbilt–Cal | `JtG3XE3XSSa6arGK1bQz` | 7:50:00.574 p.m. | 7:50:01.107 p.m. | offers 0 |

**2. Vanderbilt’s match was already committed. The size had expired.**

The 9:38 p.m. audit ran before Vanderbilt's 10 p.m. head-retention cutoff. The 10:15 p.m. read-only recheck reproduced the decision counts, named failures, late refusals and sportsbook pulls. By then the current head and snapshots had aged out. The original production SQL outputs retained in `.local/paper-t10-misses-20261206/` and the [contemporaneous receipt summary](observations.json) preserve the match publication and book expiry.

- Sportsbook working pull `working_surface_only` at 7:41:54.679 p.m. `sgo_last_seen` received 7:41:56.439 p.m. The pull’s `details` have no `timings`.
- Matched Novig spread published 7:43:01.009 p.m. Book received 7:43:00.334 p.m. `valid_until` 7:43:05 p.m. Posted +270, reference present, `net_ev` set. Offer `a76febf3c0986eb9c9a7f56054e0caac734ac3c0f2958a95544e14cecbb29831`, market `01a247e3-e92c-7e70-a464-935b1a26692d`.
- Prior matched book received 7:39:41.344 p.m., valid until 7:39:46 p.m.
- Next retained book received 7:56:58.828 p.m., valid until 7:57:03 p.m.

At the 7:50:00.574 board read, confirmation had expired 6 minutes 55.574 seconds earlier. The code treats a Novig book as executable for 5 seconds (`BOOK_FRESH_SECONDS`). A hot exact market is supposed to become eligible about 3 seconds after a request that actually started. The attempt map is process memory. Production cannot say whether those 14 minutes were a market not selected, a request never started, or a response never committed.

**3. NC State and Tulsa can no longer show the match.**

Both kicked off at 7:00 p.m. Their working offers are gone. What remains:

| Game | Early research pull | Ordinary working pull before T−10 | Next retained sportsbook page |
|---|---|---|---|
| Tulsa | 6:20:24 p.m. requested, failed `research_retention_capacity` at 6:20:30 | 6:36:45 p.m. `working_surface_only`, no timings | 6:52:40 p.m. pull; last-seen 6:52:44 |
| NC State | 6:20:34 p.m. requested, same failure at 6:20:40 | 6:37:49 p.m. `working_surface_only`, no timings | 6:53:43 p.m. pull; last-seen 6:53:47 |

Each game also has a late research task refused `research_retention_capacity_before_dispatch` with `attempts = 0`. That refusal explains a missing research body. It does not explain Vanderbilt, whose working offer was already committed.

**4. Admin has nowhere to show this.**

`/admin` covers sources, quote quality, scope, spending, fees, and the database browser. There is no per-game stage record.

Confirm result that authorizes the solution: checks 1 and 2 match. Check 3 matches and is accepted as unrecoverable history. Do not reconstruct Tulsa’s wait from the odds archive.

## What to debug

Only after the confirm checks match. One live T−10 batch, read-only on the decision, with temporary stage logs in the collector. No new provider budget beyond the current turn limits.

For every in-scope game in that batch, record:

1. Sportsbook page accepted, and the working-writer commit time.
2. Venue, market, request-started time, response time, HTTP status, `valid_until`.
3. Exact-match commit time of the working offer.
4. T−10 read time, posted price, confirmation state, and the reason the offer was sized or skipped.

Pass condition for the debug: one game that trades or passes shows all four clocks in order, and one game that is unavailable names the first missing stage. Vanderbilt’s historical gap is the template. If a selected Novig book does not start a request before the turn ends, the log must say so and the next permitted turn must be allowed to select it again. `BOOKS_PER_TURN['novig']` stays 3. Request spacing stays 0.65 seconds. Freshness stays 5 seconds unless a captured response header proves a longer venue limit.

Do not debug by raising `records.TOTAL_BYTE_CAP`, the 16,384 original-body cap, or archive retention.

## Solution

Three changes, in this order. The local checkout on `main` (`bb09f2de`) already has unpublished edits. Review them. Finish the ones that match this solution. Drop the ones that only tighten storage.

**1. Write the admin trail in the same transactions that commit the offer and the decision.**

One row per campaign, game, schedule revision, and T−10 target. Fields: sportsbook receipt time and working-writer disposition; venue, market id, request-started, response, `valid_until`, and a typed reason when a selected book does not start; match status and working-offer commit time; the price, confirmation state, and skip reason the decision read. Cap the row near 1 KiB. Do not store the raw page. Link it from the game on Dashboard, Experiments, and Admin. The paper decision’s `dashboard_offers_unavailable` path must store the last committed price and `valid_until` when a head exists, including when that size is no longer executable.

**2. Renew a Novig confirmation inside the 5-second limit.**

Set `attempted` when `read_book` actually starts the HTTP request, not when the planner selects the market. If the turn ends first, leave the market eligible. For an exact market already inside the T−10 window, schedule the next request before the current `valid_until`, using the existing 3-book turn and 0.65-second spacing. Keep the prior 429 behavior: do not tighten pacing past the spacing that already exists.

The unpublished edit in `app/collection/native_trading.py` and `app/collection/novig_experiment_depth.py` moves the attempt stamp onto dispatch and counts `ended_before_dispatch`. That part matches this fix. It still needs the renewal to land before `valid_until`, and it needs those counters written to the trail in item 1. Memory on the collector is not the trail.

**3. Hand a paid early page to the working writer even when the research save is refused.**

`_finish` in `app/collection/experiment_acquisition.py` publishes only when `saved['state'] == 'captured'`. On the deployed collector, a research refusal drops the page. The unpublished `_publish_early_working_page` runs after that transaction for an early checkpoint and calls the ordinary `worker._publish`. Keep that handoff. Research saved versus refused stays an independent result.

The unpublished change in `app/research/experiment.py` that adds the late-capture floor onto the early claim refuses the request before it is sent when paired research bytes do not fit. That does not publish Tulsa’s class of page. Leave it out of this fix unless a separate capacity change is explicitly chosen.

Ordinary pages already close as `working_surface_only`. Tulsa’s 6:36:45 p.m. pull is that path. The remaining Tulsa defect is that the pull stored no commit clock, so a match that arrives after both inputs exist cannot be distinguished from a match that waited. Item 1 is what makes the next one visible. Publish the working offer in the transaction that first has both the accepted sportsbook evidence and the venue quote. Do not wait for a later research checkpoint.

## Acceptance

- Replay the three-market cutoff fixture. A market selected but not dispatched is eligible on the next permitted turn. A request that starts is not double-sent inside the spacing and the 3-book budget.
- One fixture with research storage full: one paid early response, one charge, one working revision visible to the Dashboard reader and the paper reader, research state refused, and a second delivery of the same receipt does not overwrite a later withdrawal.
- One natural T−10 batch after deploy: every in-scope game is an on-time decision or a named missing stage. At least one traded or passed game shows all four clocks. An unavailable game with a committed head shows the price and `valid_until` on the decision and in Admin.
- Vanderbilt’s 7:43 p.m. head, read at 7:50 p.m. under the new decision writer, stores the +270 price and the 7:43:05 expiry instead of `offers: 0`.

## Out of this fix

Backup spool disk, original-body eviction policy, archive shard mix, and a second odds provider. Report them separately. They do not change these three reads.

## Prompt for the lead engineer

Copy the block below to the lead engineer. It is the assignment. The sections above are the evidence and the acceptance bar.

```
You are the lead engineer on Predict. Work with your team in this repository, on main. Do not open a second checkout, a successor repo, or a second odds aggregator.

The product failure is on the path we control. An accepted sportsbook price and a venue quote must become an exact match, then a committed working offer, in time for the T−10 decision. Dashboard and Experiments both read that committed offer. Research retention, the original-body cap, the odds archive, and backup disk are separate stores. Do not “fix” this miss by raising those caps or by replaying the archive.

Confirmed on production, read-only, December 6, 2026 Eastern:

- 60 T−10 decisions that day: 6 trades, 32 passes, 22 dashboard_offers_unavailable. All 22 stored offers 0 and no observed price.
- Vanderbilt–Cal (JtG3XE3XSSa6arGK1bQz) read the board at 7:50:00.574 p.m. and committed at 7:50:01.107 with offers 0. A matched Novig spread was already published at 7:43:01 p.m., +270, reference present, size valid only until 7:43:05. The next retained book was 7:56:58. Novig executable freshness in code is 5 seconds (BOOK_FRESH_SECONDS). The attempt clock lived in collector memory, so the 14-minute hole has no request-started record.
- Tulsa–Missouri State (bckHNwV7IhMJu2AfWwsN) and NC State–Tennessee (cjIE4qtb0qNmPZ1MH5l2) read the board at 6:50:00.360 p.m. with offers 0. Each has an ordinary working_surface_only pull before the read (6:36:45 and 6:37:49) with no timings, and the next retained sportsbook page after the read. Their working offers aged out two hours after kickoff. The next batch must show where each game waited.
- All three also refused an early research capture for research_retention_capacity and a late capture before dispatch. That explains a missing research body. It does not explain Vanderbilt’s committed head.

Unpublished edits are already on main at bb09f2de. Review them before writing more.

- Keep, and finish: early checkpoint pages call the ordinary working publisher even when the research save is refused (app/collection/experiment_acquisition.py). Mark a Novig attempt only when read_book starts the HTTP request, and count books that were selected and never started (app/collection/native_trading.py, app/collection/novig_experiment_depth.py).
- Leave out of this fix: adding the late-capture byte floor onto the early claim (app/research/experiment.py). That refuses the request before it is sent. It does not publish the page.
- The paper-board edit that counts sizing errors is adjacent. The required decision change is stronger: an unavailable decision stores the last committed price and valid_until when a head exists.

Build, in order:

1. An admin trail row per campaign, game, schedule revision, and T−10 target, written in the working-offer commit and in the decision read. Hold sportsbook receipt time and working-writer disposition; venue, market, request-started, response, valid_until, and why a selected book did not start; match status and commit time; the price, confirmation state, and skip reason. About 1 KiB, no raw page. Show it from the game on Dashboard, Experiments, and Admin.

2. Renew an exact Novig book that is already inside the T−10 window before its valid_until. Keep 3 books per turn, 0.65-second spacing, and 5-second freshness. If the turn ends before dispatch, that market stays eligible next turn. Persist the start-or-not-started fact on the trail. Do not leave it in process memory.

3. Publish the working offer in the transaction that first has both required inputs. A research refusal must not drop a page we already paid for and parsed.

Acceptance, before you call it done:

- The three-market cutoff fixture: a selected book that never starts is eligible next turn, and a started request is not double-sent inside the existing limits.
- Research storage full: one paid early response, one charge, one working revision visible to Dashboard and the paper reader, research marked refused, and replaying the same receipt cannot overwrite a later withdrawal.
- One natural T−10 batch: every in-scope game is an on-time decision or a named missing stage. One success shows all four clocks. One unavailable game that has a committed head shows the price and valid_until in the decision and in Admin.
- Replaying Vanderbilt’s 7:43 p.m. head at a 7:50 p.m. read stores +270 and the 7:43:05 expiry, not offers 0.

Confirm the production checks in docs/engineering/predict-data-flow-audit-20261206/tech-lead-action.md before changing behavior. If a check does not match, stop and correct the diagnosis. Stay inside the recorded credit limits and preserve Stop choices and source pauses.
```
