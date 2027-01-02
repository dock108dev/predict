# Paper Trading

Open **Paper Trading** at `/paper-trading`. The top line separates owner
enablement, collection, worker status and readiness for new checks. Check
the observation time. Missing or stale health leaves processing unconfirmed.
Use **Admin → Preferences → Paper Trading** for Stop and Enable. On a failed
read, Admin labels the last known state. Stop targets only that period.
Reload settings to reconcile an uncertain response. Stop persists across
restarts and upgrades, including a Stop before the first automatic start.
Earlier reservations still reconcile and fills can still grade or change.

The installed owner web service checks every 30 seconds, even with no browser
open. With no prior period or earlier schedule it starts the simulation once
collection is active, fees are included and storage checks pass. Existing
source holds and credit limits apply. Only the collector performs independent
checks. This grants no Live access. An explicitly stopped period needs Enable.

**New checks · Blocked** means the current period cannot admit comparisons.
The service can start a fresh period automatically after the known
reference lookup failure or after a recoverable storage or capture
interruption. A consumer can first finish the intact prefix without HTTP.
It preserves the original gap and waits for new publications. After a day
of activity the service can also open a new period at a quiet boundary to
keep exports manageable. Earlier checks still count against repeat attempts.
Filters span periods. Refresh before using Stop if the period changed.
See [delivery recovery](markets-experiment.md#a-period-with-a-recorded-delivery-halt)
for eligibility and exceptions. Open the dated halt link for the exact
period in [Support](paper-support.md#diagnose-a-gap).

Paper Trading and Support check current status again 15 seconds after each
read while visible. A failed read leaves readiness unconfirmed. A pending
packet or overdue timer triggers a delay notice at 30 seconds. The notice
clears on the next successful status read after the delay resolves.
The worker and admission deadlines stay independent of this display rule.

Use **Refresh** for a newer history snapshot. Audit notes work pending at
the snapshot. **Coverage gaps in this range** links to the dated evidence
even after recovery. Zero recorded positives during a gap leave the total
unknown. With zero recorded offers, a dash means the ratio has no denominator.

An interrupted SportsGameOdds reference closes affected offers. A status
change alone cannot reopen them. Check **Admin → Operations → Sportsbook
reference freshness** for the last committed quote check. A successful HTTP
response can still leave quotes stale. After a clean restart a temporary
reservation can delay schedule resumption. Resuming keeps the original quote
times. A pause or outage still requires a new accepted page.

## Population and clocks

The default includes today and up to six prior UTC dates. When more than
20,000 revisions would match, it skips whole older dates and displays the
range actually loaded. An explicit start stays fixed. Both dates
are inclusive, from midnight on the first date up to midnight after the
last. Choose up to 366 days. Each bounded input accepts up to 20,000 rows.
A larger scope requires a shorter range. Missing coverage cannot establish
that no opportunity existed.

| View | Evidence included from all retained reviewer periods |
| --- | --- |
| Offers (default) | Positive revisions that passed the paper rules saved at observation |
| Audit | All recorded positive revisions in range, including exclusions, grouped by positive interval |
| Decisions | Comparisons admitted in range, using their commit time |
| Trades and Results | Fills made in range or with a grade or correction recorded in range |
| Settings | Future rules, independent of the date filter |

A purchase counts once at its latest recorded grade at the report cutoff.
A later correction can bring an earlier purchase into a second date window.
Do not sum overlapping populations. Select the combined range to deduplicate.
The daily views exclude earlier policies. Use [Admin → Support](paper-support.md)
for exact evidence, original exports and diagnostics.

Capture runs only while Paper Trading is enabled and the
collector has eligible inputs. The consumer follows committed exchange,
reference, mapping, schedule, fee and authority changes in delivery order,
even with the browser closed. A source timestamp, receipt, accepted
publication, observation, admission, dispatch, response, persisted verdict
and execution describe different events. Observation uses the accepted
transition or scheduled boundary, even after a delayed drain. Use the
earlier known game start. Keep gaps and stale warnings with any conclusion.

| Path | Recorded population | Fresh checks and simulated purchases |
|---|---|---|
| Kalshi and Polymarket US | Committed supported pregame full-game moneylines, spreads and totals with exact positive Markets EV for the standard $25 net-profit target. Includes thin and previously purchased games. | Only within the saved scope and time window, with fees enabled and current authority. Economic checks use a separate risk model. |
| Alternate lines | Same valuation within the configured Markets posted odds limit saved when Paper Trading is enabled, normally ±500. | Same safeguards and the alternate window. |
| Fee-disabled valuations | Positive under the saved hypothetical fee mode, marked separately on the revision. | Local only. |
| Novig | Separate stake-based Markets path without the supported native verification and execution contract. Outside reviewer denominators. | None. |
| Custom size, display-only estimates or group winners | No separate observation. Search the underlying standard offer. | Display controls have no trading authority. |
| Missing fair input, lost continuity or unavailable valuation | No supported positive valuation until inputs return. A previously observed interval can end with unknown economics. | No inference of a loss or negative EV. |

A line identifies an occurrence, venue, exact selection, side, strike,
settlement context and event mapping. A positive **interval** starts on
entry and retains its origin across material **revisions**. A native ID
replacement with the same selection records a revision. Mapping or schedule
changes can create a new identity. A known zero, negative valuation,
withdrawal, expiry or interruption ends continuity. Return begins a new
interval. Stop ends the current observation period. Restarting the worker
resumes the durable queue. Re-enabling Paper Trading preserves game claims
and starts a new observation period.

A price, available quantity, reference pair, role, anchor, fee basis,
trigger version or eligibility boundary can change the saved evidence.
Repeat timestamps do not create new revisions. For a complete book, a
quantity above both the required order and configured minimum need not
change retry eligibility. A weak-only refusal can defer a comparison.
Every rule edit preserves a revision. Narrowing the leagues to NBA and
restoring all leagues cannot spend again on the same failed NBA comparison.
Admission checks prior order economics within the current observation period. A new order or the
first transition from weak to purchase range can justify a fresh comparison.
Cycling back to a previously admitted qualifying state cannot. A changed
comparison rechecks all potential winners.

### How an offer becomes a trade

1. **Markets** records a supported positive at the standard $25 net target.
   Paper Trading estimates the full order at its own saved risk and fees.
   These two EVs can differ.
2. **Screening** checks the saved inputs, scope, role and window. An unopened
   window excludes the line before new independent requests. If the quote
   remains valid, the opening boundary triggers another screen.
3. **Eligibility** combines that screen with the provisional paper EV,
   odds, quantity and depth checks. The saved `purchase_range` flag decides
   which revisions appear in Offers. Changing settings cannot reclassify
   an earlier observation.
4. **Verification** requires admission under the current controls and budgets.
   An in-window comparison can include weaker lines too. Fresh exchange and
   sportsbook evidence must pass together, including a new EV calculation.
5. **Selection** applies the saved priority among verified contenders.
6. **Execution** checks a separate fresh book against the limit, depth,
   fees, EV and deadline. Only a selected offer can fail here. Trades and
   Results follow the actual simulated fills.

Use **How an offer becomes a trade** on either page. Audit shows the furthest
stage in each interval. Its counts and CSV still use distinct opportunities.
The list shows each matching revision and attempt under its game, so a later
exclusion can appear beside an earlier fill without becoming a second fill.
**Paper history** from Markets opens Audit for that exact line.

### Review a saved line

Select an attempt to open the reading pane. On phones use **All offers**
or the corresponding return action. The dated URL pins a revision and check
in Offers and Audit, or an observation in Decisions and Trades. Refresh
finds that record again within the current filters. A stale download requires
a fresh snapshot. A missing selection never opens a newer quote automatically.

**Fair odds** shows the original same-book pair separately from an independent
reply. **Trade details** compares the Markets cost at the net profit target
with the purchase and fee at the simulated risk. **Timeline** opens the
chronological receipts and links to exact Support evidence. None of these
actions requests a new quote.

In Results, **Comparable CSV** contains the wins and losses used for both
sides of the comparison. **All fills CSV** retains active, pushed, void and
unresolved rows as well. Inspect a single result directly. For multiple
results use the chart slider or **Cumulative values** in fill order. Each
link opens that trade at the report cutoff.

### Read an example

- At T−120 a main shows +1.8%. It enters Audit immediately. Local validation shares Markets pricing and rebuilds the reciprocal pairs for the same event, side and strike from the saved inputs. It checks the distinct trusted books, each de-vigged probability, the lowest probability and tie-break, then reconciles timestamps, identity, quantity, fee, debit and exact EV. A contradiction or unknown blocks purchase. This cannot independently confirm a provider's inputs.
- An identical later receipt can supply one corroborating observation. An exchange-only renewal establishes the same displayed price and size. It cannot establish that the reference survived. No renewal extends an execution clock.
- At T−60 an unchanged main is screened again. An in-window weak line can receive fresh checks under existing capacity rules. If paper EV improves from +1.8% to +4% and the other rules pass, the qualifying revision appears in Offers. Both requests must be sent again on a qualifying revision to count toward purchase-range coverage. An EV of +0.004% is positive even if a two-decimal rendering rounds to zero.
- A **comparison** freezes the competing members for one game and rule. Each member **attempt** needs its own exchange evidence and an eligible post-admission SportsGameOdds request. Compatible members can share a fresh event page. Both checks must finish within five seconds and before earlier expiry. Keep valid individual legs even when the combined save is late.
- A verified +4.17% main can beat a verified +11.23% alternate under main-first. A **fill** requires another book with enough legal quantity at the original price or better within five seconds after selection and before any earlier cutoff. Losing depth leaves a selected, unfilled decision. The displayed purchase is a simulation.

Use the [five coverage ratios](markets-experiment.md#read-a-run) with these
expanded origins. A send can fail. An on-time economic rejection can be
conclusive. One attempted leg cannot pair with a different attempt. Missing
denominators are unavailable. Never extrapolate unseen origins from a ZIP.

## Change future decisions

The [rule contract](../app/comparison/paper_rules.py) starts at version 0.
All supported sports and leagues, both venues, full games and both line
roles are enabled. A main opens at T−60 minutes and an alternate at T−30.
Both close exclusively at T−5. The largest full legal quantity under $10
all-in must meet exact effective American odds from −300 through +300 and
at least 3.00% after-fee EV rounded half up. For example, 2.995% passes.
The highest-EV qualified main wins. Otherwise take the nearest qualifying
alternate to the main in each market, then choose the one with fair
probability closest to 50%. Ties favor higher EV, then stable offer ID.
Highest EV across all eligible lines is optional.

Limit sports, leagues, venues, markets and roles independently. Empty sport
or league lists mean all, subject to the other selection. Choose 0.01–100%
EV in basis points, $0.01–10 risk in cents, 0–1,000,000 whole contracts at
the best price, and narrower signed odds using +100 for even money. Open
within 24 hours and close at least five minutes before start. Alternates
cannot open before mains. Full legal depth, fees, two trusted complete pairs
for the exact line, identity, independent verification, execution, source
holds, account reserves and one simulated purchase per occurrence remain
mandatory.

Preview evaluates up to the last 500 retained reviewer revisions across periods at their original
clocks. The diff compares provisional screens. It cannot predict external
availability, queue order or fills. Apply checks the current owner and
version under the publication lock and rejects outstanding work. When Paper Trading is
enabled, a new snapshot applies the rules to current offers going forward.
An interrupted edit either commits the version and snapshot together or
neither. Refresh before retrying an uncertain save. Restoring prior values
appends a version. Settings alone cannot enable Paper Trading. Earlier policies
remain in force for existing work. Initial settings only describe startup. Use each revision's
`markets.rule_id` and each attempt's `rule_id` for historical decisions.

## Investigate and reconcile

Each Offers or Audit row separates the latest matching **Markets** price and local
validation from the independent result. **Local only** means the saved
inputs passed reconstruction with no independent sends recorded. **Both
sent** can still lack a verdict. A conclusive rejection may have no usable
checked EV. Open **Coverage, decisions and API usage** for denominators,
unknown charges and comparison costs. Support shows faults over the full original period.

Filter Offers or Audit by UTC dates and the recorded terms. A revision must match
the selected numeric and category filters together. Counts, peak EV,
purchase-range gaps, the latest outcome or retained purchase and **Filtered
CSV** use only those matching revisions. Each interval counts once. Both
requests must belong to the same attempt. If version 0 received both checks
and version 1 received neither, filtering for version 1 shows that interval
under Missing requests. Expand it to see earlier checks marked Outside filters within that view.
Audit includes revisions that never met the paper rules. The date filter uses UTC.

An **incident** groups attributable failures by stage, source, cause,
league and market. Exact-pair recovery needs the corresponding game, line,
side and book. Grading recovery needs that game. Compare distinct affected
intervals with those reaching the same stage and scope. Failed request IDs
are deduplicated separately. The two equal comparison periods span
enablement through the last evidence clock or Stop.

Recovery requires a later admission, timely confirmation of the failed
leg, qualified combined result, simulated fill or resolved grade at the
corresponding stage. A further failure reopens the incident. After an
exchange timeout, a successful HTTP response with a moved price shows
connectivity and an economic rejection. The timeout stays open until a
timely exchange confirmation. In `incidents.csv`, `response_at` and
`economic_at` show partial evidence after the latest failure. Compare
`success_at` with `last_at` to distinguish recovery from recurrence.
Silence, an intentional hold or Stop cannot prove recovery. Admission history keeps
one clock per blocker per revision, so repeated identical refusals can be
underrepresented. Incidents are run-scoped.

Support estimates how many more fills the **decision pool** might
support from retained history across runs. Delivery counts inside that
pool. Larger comparisons, unresolved work, delivery or host constraints
can refuse a new comparison earlier. The estimate needs at least ten fills
and a day between the earliest and latest attempts. See the
[acceptance evidence](paper-acceptance.md) for measured limits.

**Filtered CSV** follows the current filters across pages. The full period ZIP in Support
ignores display filters. Both reject a stale cutoff. Refresh and retry if
a receipt, grade, rule or delivery state changes. Snapshot tokens are local
to the database and can change after restore. Keep the manifest and input
tape with each export. Start with [the independent census](markets-experiment.md#reconcile-a-controlled-replay).
For `markets-2` supply canonical `game`, `venue` and ISO `observed_at` for each
positive transition. Compare both unmatched lists and the ratios per game
and venue. The reader checks rule lineage, attempt versions, incident impact
and distinct request membership and charges. Run [weekly replay](weekly-paper.md)
for selection, exact execution and grade reconciliation.

Follow `intervals.csv` to `revisions.csv`, then match `market_revision_id`
in `opportunities.csv`. Use episode in `groups.csv`, member IDs in
`requests.csv`, `fills.csv` and `grades.csv`, and `incident_members.csv`
to join `incidents.csv`. Review `rules.csv` in version order. Source receipts
and exact values remain inspectable after the temporary working heads
rotate. An uncertain charge remains unknown. Account-wide outstanding
reservations outside the run require separate operator reconciliation.

For a coordinated offline copy of the SportsGameOdds account ledger, use

```sh
.venv/bin/python -m scripts.reconcile_market_opportunities snapshot.zip inputs.json --ledger ledger.sqlite
```

The ZIP's `reservation_keys.csv` enumerates possible local pull IDs. The
guarded collector binds exactly one anchor to an actual reservation in
the existing ledger. This key never goes to the provider. Members added
before dispatch can share a page. An anchor can also become ineligible
before dispatch. A key alone proves neither reservation nor dispatch.
Only the matching account trace establishes a reservation. The offline
join reports recorded charges, unresolved exposure, missing request links
and reservations without a saved SQL receipt, including interruptions.
It does not change any ledger or upgrade verification coverage. A ledger
copied at another time can have different settlements or missing traces.
Keep unmatched entries unresolved and retain the copy privately.

## Upgrade and rollback

1. Keep release, collection and activation under owner control. Inventory the current and stopped run IDs, settings, latest delivery cursors, pending checks and executions, outstanding charge reservations, fills and grade versions. Save a consistent export and verify an isolated restore of the coordinated backup, grants, source pauses, Stop and account ledgers. Check [space for staging and recovery](paper-capacity.md).
2. Use the existing [maintenance and grants procedure](postgresql-roles.md) through migration 172. It adds rule history, occurrence claims, evidence links and guards. It neither starts work nor backfills or rewrites older decisions. Upgrade the reader, publisher, collector and grader together before enabling Paper Trading. An earlier schema can still show legacy studies. A stale worker cannot safely operate the reviewer.
3. Migration 173 adds optional, bounded first-failure context to the existing delivery gap. Migration 174 adds the [online reference archive, progress clocks and indexes](main-storage.md#allocation-and-rollover). Confirm all migration checksums and the split grants. Verify a reconstructed detection and the original admission or exclusion, retained purchases, late holds, grade versions and the consumed frontier on an isolated restore. Use authorized maintenance for a pending migration. The earlier class-only record remains valid. No worker can restore the missing interval. Follow the [read-only preflight, isolated inspection and recovery checks](markets-experiment.md#a-period-with-a-recorded-delivery-halt). Check current authority, earlier schedules and unresolved work. Stop an earlier owner only with explicit approval. An existing immutable retirement cutoff must elapse. Keep the corresponding holds and execution safeguards in place. Verify outstanding reservations against the ledger, check unresolved overlapping games and verify worker health before manual re-enablement. Retain earlier fills under their original policy. Existing occurrence claims continue across Stop and re-enable. Distinct rematches need separate occurrence evidence.
4. To verify operation, check disk, SQL, backup headroom, account entitlement, reserves, source health and normal Markets cadence. Keep [account verification](https://github.com/dock108dev/predict/issues/204) separate. No additional paid early review is enabled.
5. To roll back with owner approval, target Stop at the current period, reconcile outstanding work without crossing a halt, verify that sends and fills cease, and retain compatible readers, grading and export for protected evidence. Do not drop columns, unlink proofs, restore over newer decisions or run an older collector against active reviewer work. If a chain is damaged, preserve the last contiguous cursor and gap, investigate on an isolated restore and reconcile uncertain requests before any restart.

## Retirement inventory

| Disposition | Scope and reason |
| --- | --- |
| Keep | One owner endpoint, dated history, exact offer links, preview and future settings. Keep immediate targeted Stop, pending reservation recovery, source holds, signed Paper reconciliation, fenced Live authority, ingestion and grading for outstanding obligations. Preserve migrations, receipts, decisions and corrections. |
| Move | Admin → Support owns exact availability, $25, Main-first, Markets and campaign records, missed checks, audits, earlier tickets and original replay files. Generic old links lead to Paper Trading. Exact links require the retained identity. |
| Delete | Experiment launcher and selectors, campaign creation, revision, scheduling, comparison and restart, old study start commands, Novig activation, placement CLI and campaign conversion UI/API. Removed pages, scripts and styles cannot reopen them. Invalid and ambiguous targets never select a newer record. Only disposable fixtures seed old policies. |
