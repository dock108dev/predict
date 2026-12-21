# Repair pregame game matching across Predict

Historical assignment. For current scope and installed state, follow the
[engineering handoff](../development.md#engineering-handoff).

Paths under `.local/` and `test-results/` refer to evidence retained in the
original checkout. These records are optional and private.

December 18, 2026. Local repair and verification. Checkout baseline `d37445a4f1dfca6a08bdcfb2ad1e99e42e178c45` on `main`. The December 17 repository audit verified the underlying code at `ff0933b6b80f9f085d60b72c7034927ceaa93c97`. Check the installed identities again before building or replaying.

## Decision

Give Predict one evidence-backed view of which current source records represent the same sporting occurrence. Resolve provider team IDs, abbreviations and name variants as part of source identity. Use verified occurrence membership for the Games list and detail, the Markets schedule and coverage, and navigation between them. Repair independently proven sportsbook occurrence links in the existing native publisher so eligible offers can receive their exact reference and valuation. Keep event grouping, sportsbook reference eligibility, and settlement equivalence as three distinct proofs.

| Approach | Consequence |
| --- | --- |
| Collapse rows with the same displayed teams and kickoff | Quicker visual fix. Games would still page and count source IDs, offer evidence could remain split, and ambiguities such as rematches could be hidden. |
| Resolve occurrence membership once, reuse it, and repair the exact financial joins supported by evidence | Recommended. Fixes the list and detail together and makes each missing price or valuation traceable. Requires preserving exact member keys through the readers. |
| Rekey all source and historical records to a master event, or widen fuzzy matching across the slate | Larger migration and rollback surface. A bad join can attach the wrong sportsbook line or paper grade. Source-only games and historical Original links would become dependent on a new key. |

The existing application already separates display and payout identity. The new work applies that rule to the installed product and makes the same verified occurrence membership available to its schedule readers. Start with the existing working tables, current collectors, registries and link evidence. Require a durable additive mapping only if the implementation cannot meet current link stability and safe revision handling from the stored evidence. Use the existing storage and release procedures if a migration becomes necessary. [Current identity contract](../contracts/predict-current-1.md#identity-clocks-and-notices) · [Installed routes and identity](../architecture.md#identity-and-calculation)

## What failed

The owner saw six Cincinnati–Alabama rows at 2:30 p.m. Eastern and two Colorado State–Nevada rows at 4:30 p.m. Eastern in Games → Upcoming. At 1:49:12 p.m. Eastern the installed hosted Games read implementation reproduced both cases against the operating database. Web, collector and archive reported `71e1a2f61fa4d1e57b0a1a56b24a174ef6dcc30c`. The local dev reader returned zero eligible rows under its saved hosted acquisition-owner configuration. Evidence here is the hosted server reader and targeted read-only SQL, with the owner’s paste providing the browser witness. The hosted and local reads made zero provider requests. Exact snapshot revisions, source details and the bounded probe are saved in `.local/pregame-occurrence-20261218/hosted-games.md` in the original checkout.

| Cincinnati–Alabama current Games key | What the hosted reader showed |
| --- | --- |
| SportsGameOdds `1XWtSb9uoALdAIYB0bWe` | SportsGameOdds prices, including Novig Alabama −488, ProphetX Cincinnati +495, spreads and totals |
| `novig:01a2511d-626e-78a1-90ee-d41e39f3e42a` | Native Cincinnati +488, EV unavailable |
| `kalshi:KXNCAAFGAME-26DEC18CINALA` | Native Alabama −525, EV unavailable |
| `kalshi:KXNCAAFSPREAD-26DEC18CINALA` | Empty price cells |
| `kalshi:KXNCAAFTOTAL-26DEC18CINALA` | Empty price cells |
| `polymarket_us:356592` | Native Alabama −506, EV unavailable |

The schedule query combines SportsGameOdds events and schedule frames with native heads whose key is `COALESCE(o.sgo_event_id, o.venue || ':' || o.native_event_id)`. Games paginates those raw identities. Its price query selects exact `(event_id, start)` tuples, then its line buckets attach prices by event ID and family. The same event ID at a second schedule revision can therefore lose start isolation at attachment. The browser renders the server rows directly. Markets already has a separate schedule display grouper from the December 11 duplicate incident, but it drops the member keys Games needs for price hydration and detail. [Games data assembly](../../app/dashboard/data_upcoming.py#L164) · [Schedule query](../../app/storage/native_trading_dashboard.py#L600) · [Exact offer lookup](../../app/storage/native_trading_dashboard.py#L870) · [Markets schedule grouping](../../app/storage/native_trading_schedule.py#L9) · [December 11 incident](phase2-20261122/queue.md#december-11-dashboard-kickoff-tolerance)

- **Cincinnati lost the reference lookup.** SportsGameOdds stored the Cincinnati away role as source-local. Kalshi and Polymarket US stored the canonical `NCAAF:NCAA140` role and were `occurrence_unmatched`. Novig had the exact SportsGameOdds event permalink but an unresolved native subject role and no retained subject-role proof for it. The stored candidate reported `team_role_conflict`, and the offer link reported `occurrence_identity_conflict`. Those are the actual reasons on the three visible native price snapshots, with null reference and null EV. Across the five venue-local rows there were 356 active native offer heads with no stored EV, including alternate lines. The SportsGameOdds event held 24 provider-available main full-game sides across BetMGM, Caesars, DraftKings and FanDuel. Match exact lines, clocks and payout terms before counting any recovered valuation. [Native event link](../../app/collection/native_trading_identity.py#L242) · [Reference eligibility](../../app/storage/native_trading.py#L178)
- **Kalshi already knew those three event series share a game.** The moneyline, spread and total event records carried the same native occurrence ID `KXNCAAFGAME-26DEC18CINALA`. The fallback uses each family’s `native_event_id` in the Games key, fragmenting the schedule before any cross-provider link. All 62 spread and 38 total heads had an unknown main-line classification and no reference deadline, so the main-line grid excluded their prices. The separate series keys also had no SportsGameOdds fallback. [Native occurrence field](../../app/collection/dashboard_kalshi.py#L323) · [Schedule fallback](../../app/storage/native_trading_dashboard.py#L636) · [Main-line filter](../../app/storage/native_trading_dashboard.py#L889)
- **Colorado State had one outdated offer link.** SportsGameOdds `egSmJ7pt4Ymg0zFOCQge` carried the three Novig prices from the owner’s paste, and its ordered roles and typed Novig evidence supported the match. Seventy-one current heads had the match and five held stored EV. A single unknown-main Novig spread head last published December 17 at 4:52:35 p.m. Eastern still had `occurrence_unmatched`, creating the empty `novig:01a27ba0-6965-7531-82ae-cecc22e27051` row. Re-running the current linker on retained facts matched that head. The normal NCAAB list exposed both rows while a search for `nevada` found only the full-name row. Test membership repair, exact publication convergence and the unfiltered list. [Native publication](../../app/storage/native_trading.py#L513) · [Games membership and price hydration](../../app/dashboard/data_upcoming.py#L180)

The NCAAF normalization probe found `Cincinnati` is already present in the college entrant data. The general SportsGameOdds registry resolves `ALA` and `Alabama Crimson Tide` but returns unknown for `CIN`, `Cincinnati` and `Cincinnati Bearcats`. In the NCAAB institutional fallback, `Colorado State Rams`, `Nevada Wolf Pack`, `Florida Atlantic Owls` and `Loyola (IL)` resolve, while bare `CSU`, `NEV`, `FAU` and `Loyola` need other evidence. Trace the route through those registries before adding entrant data or promoting a Novig subject alias. [SportsGameOdds roles](../../app/collection/sportsgameodds_current_rows.py#L45) · [College role resolution](../../app/collection/native_trading_identity.py#L183)

## Engineering plan

### 1. Capture and measure the present behavior

- Freeze small, sanitized replays for both December 18 matchups from retained schedule/current-event and native quote records. Keep source ID, market and outcome IDs, league, ordered source and verified roles, exact native and source start, game/occurrence and link fields, publication and receipt revisions, and the reference disposition. Preserve the record or receipt pointer for each input. Use the saved read clock to replay the pregame view after kickoff. Use Loyola Chicago–Florida Atlantic and Piedmont–Charleston Southern as controls when the same inputs are available. Piedmont can remain visible as a source-only game with SportsGameOdds quotes. Use the owner’s paste as corroboration and label any synthesized inputs.
- Trace each source record from schedule/native admission to game linkage, exact sportsbook reference selection, publication, Games list/detail, Markets schedule and paper eligibility. Separate source availability, absence of identity proof, a conflict or multiple candidates, an exact reference miss, market eligibility and source delay. Explain the blank Kalshi rows independently of occurrence identity.
- Run a bounded, read-only census of the affected pregame slate using retained inputs. Include the enabled six leagues and full-game moneyline, spread and total where the retained sample has coverage. Report per league, provider and family which records were present, and the denominators for schedule/native sources, verified games, split groups, conflicting or unresolved members, absent exact references and current EV. Independently adjudicate the two owner cases, changed or disputed joins in the replay, and negative cases. Report confirmed false splits and false joins separately from unknown cases. An EV count by itself cannot measure matching accuracy.

### 2. Resolve team names and abbreviations before matching games

- Inventory distinct raw team labels, provider abbreviations and typed team or subject IDs in the two incidents and the retained slate sample. Trace the resolver actually used by each source. Cover full institutional names, short names, school-plus-mascot names, city or campus qualifiers, former names where the applicable season supports them, and provider shorthand. Reuse the existing lookup normalization for case, spacing and punctuation. Keep meaningful accents, digits and word boundaries, and add a reviewed spelling variant where evidence supports it. Preserve the original label and typed ID alongside the verified team, source and role, mapping method, and registry version or retained evidence. [Name lookup normalization](../../app/normalization/names.py#L1)
- Resolve against the existing source-specific mappings, team registries and reviewed season membership. Scope short codes by provider, sport, league and season, with the applicable competition, campus and division facts where relevant. A typed identity and an alias pointing to different teams is a conflict. A short code with competing candidates stays unresolved unless another independent source fact establishes the team. Retain and review unresolved variants without introducing a global abbreviation table, mascot-only matching, or title similarity as identity proof. A verified team alias establishes a participant. Joining the game still requires both ordered roles and occurrence evidence. Assert that the named selection remains on the correct participant and signed line, such as the Cincinnati moneyline and Colorado State +4.5, with the same original offer ID.
- Carry verified aliases into search for the resolved games, including when the short name appears only on a member that contributes no displayed price. Search tests must cover full and shortened team names, different case, and supported matchup separators such as `at`, `@` and `vs.`. Read home and away from structured evidence, including neutral-site records. `vs.` and title order by themselves carry no home/away proof. An ambiguous search term can return multiple distinct games.
- Re-evaluate affected current links when a reviewed mapping or provider subject-role witness changes. Test both late evidence and correction of a conflicting mapping. Keep historical labels, offer IDs and exact source clocks as originally saved. Report counts of distinct variants observed, verified, ambiguous, unresolved and conflicting by provider and league, with examples and affected occurrences. Label variant handling that the retained sample could exercise only with fixtures.

| Variant replay | Expected result |
| --- | --- |
| `CIN at ALA` and `Cincinnati at Alabama` | With the retained provider/role evidence, both resolve and search to the same verified NCAAF occurrence. `CIN` in an NFL source continues to resolve to Cincinnati Bengals. Alabama State and Alabama A&M remain distinct from Alabama. |
| `CSU at NEV`, `Colorado State at Nevada`, and the Rams/Wolf Pack forms | With the verified NCAAB roles, all forms find the same game. A `CSU` token also used for Charleston Southern or another school cannot force a match. Nevada and UNLV remain distinct. |
| `Loyola Chicago`, `Loyola (IL)`, and `FAU`/`Florida Atlantic Owls` | Retained or reviewed evidence resolves the intended teams. Loyola Maryland and Loyola Marymount remain distinct. A provider that supplies only `Loyola` and lacks disambiguating facts stays unresolved. |
| Provider ID disagreement and formatting changes | The same verified team survives harmless case, punctuation or spacing changes. A label contradicting a verified source ID, an expired season alias, a mascot shared by two schools, and a neutral-site title with unknown roles cannot authorize a join. Include representative abbreviation and collision cases from the other enabled leagues. |

### 3. Resolve the game once and keep its source records

- Project a game occurrence with a stable current navigation key, verified ordered team IDs or an explicit unknown, display title and scheduled start, lifecycle, and the exact source member keys and their evidence. Model separately a provider’s multiple market-family event IDs for the same game, each source event/start observation, and its exact offer IDs. Keep previously issued current game links resolvable where their exact member still exists. A superseded or ambiguous link must have a truthful outcome. Historical URLs continue to use their saved evidence.
- Reuse accepted native occurrence IDs and typed provider links when independently observed and consistent. Apply source/league/season-scoped alias and ordered-role evidence from existing registries or reviewed retained facts. A unique exact schedule candidate can support a display grouping when all required occurrence facts agree. A nearby display/timing candidate must satisfy the existing league, ordered roles, game-number, uniqueness and whole-group 15-minute bound. Preserve stronger existing league guards, including MLB doubleheaders. A missing role, contradictory typed ID, conflicting start revision, ambiguous replacement or competing anchor stays source-local or unresolved until adjudicated. Preserve the positive and rejected evidence. A loose abbreviation, normalized title, first candidate or transitive time chain cannot authorize membership.
- Keep the existing source ages and distinguish the display clock, exact source occurrence starts, and earliest confirmed pregame cutoff. Read a coherent committed view. Handle late schedule arrival, correction, withdrawal, refresh/restart and simultaneous readers without remapping previously issued exact offer or historical IDs. Use deterministic grouping and bounded candidate selection.

### 4. Complete the user flow and repair verified valuation gaps

- Use the same occurrence membership for Games and Markets schedule coverage. Search across verified labels and member aliases before determining matching groups. Group before counting and pagination. Keep schedule-first reads bounded to the visible page when there is no odds filter. When price filters decide membership, apply them to eligible prices on each occurrence and preserve partial-count behavior on timeout. Keep deterministic order, date/sport/family filters and existing stable navigation controls.
- Hydrate Game detail and list tiles from the exact members of the group with original source IDs and starts. Keep the summary’s existing selection policy. Detail retains all supported current offers, applicable sportsbook references, alternate and last-observed states, with distinct price-source labeling. One member’s stale or withdrawn price must clear only its own dependent result. Keep Math, Follow, History, T−10 and Original links tied to the offer/source/revision they open. Update the requested versus canonical detail identity check and supply the explicit SportsGameOdds member and its kickoff for Experiment participation. A schedule-only game stays discoverable. An unproven member remains inspectable with an honest limitation.
- In the existing publisher, close defects where an independently verified occurrence has a valid SportsGameOdds anchor. Fix evidence-driven normalization, link selection and republishing as needed. Trigger bounded reevaluation when identity evidence materially changes, including for still-active heads that miss a quote refresh. Exercise a new catalog subject-role witness and a corrected schedule anchor. Keep ordinary reprices scoped to their exact dependencies. Use the existing committed publication owner and demonstrate convergence and idempotence while preserving the original source observation clock. Recompute only when the exact accepted occurrence, side/line/period, complete reference, settlement rules, fees, depth, freshness and kickoff support it. Keep exact withdrawal and invalidation. Preserve distinct direct YES/win, NO/not-win, Long/Short, period, alternate, tie/push, overtime, void/postponement and settlement rules. Proof that two records describe the same game supplies no reference by itself.
- Verify the effect on paper and the active Novig study locally. Preserve immutable decisions, grades, captured inputs and original exports. Confirm identity fixes cannot double-submit a paper decision or reopen a closed window. If evidence exposes two source schedule rows competing for the same future decision, prevent duplication using the existing paper owner and protect its exact source, schedule, revision and occupancy boundaries. The hosted paper campaign and acquisition controls continue under their existing owners.

### 5. Verify in the normal product and close the assignment

| Check | Evidence required |
| --- | --- |
| Two incident replays | Both verified matchups render one Games entry each. Cincinnati detail retains the currently applicable exact recorded prices and source links from all supported members. Colorado State detail retains its qualified prices and no empty duplicate. No expected price is invented where the original member supplied none. |
| Team names and abbreviations | Pass the variant replay matrix through actual source normalization and the Games flow. Compare canonical team and occurrence IDs, preserve the original names, show that equivalent searches find the same game, and verify that ambiguous or contradictory labels authorize zero false joins. |
| Group integrity | Positive and negative cases cover reviewed aliases, source-only games, missing aliases, same-title opponents across leagues, reversed/neutral roles, rematches, doubleheaders, same source ID at successive starts, schedule replacement, conflicting typed IDs, multiple anchor candidates, frame-only schedule, and the 15/16-minute chain boundary. Every accepted membership carries its evidence. All reviewed adversarial cases refuse a false join. |
| Valuation and replay | For proven occurrence misses with valid exact inputs, replay shows the specific native offer, its source quote and recomputed amount-specific value. For incomplete, stale or incompatible inputs, keep price evidence and show the correct unavailability. Withdraw a reference and verify the dependent value clears while Original and the other member prices remain available. Verify frozen paper records and original export digests before and after, and exercise once-only future decision and earliest cutoff. |
| Normal browser flow | Run a signed-in PostgreSQL-backed replay through the ordinary collector, committed current tables, Games and Markets at phone and desktop widths. Verify search by abbreviation and full name, page boundaries, filtered totals, partial reads, Game detail, Follow, Math, and applicable saved/research links. Passive reads schedule zero acquisitions and zero calculations. |
| Ordinary and busy readers | Compare representative same-slate API/SQL timings and receipt-to-screen behavior with the baseline where affected. Keep bounded member queries in place and explain measured changes. Run the existing affected portable, SQL and browser preflight and source-to-screen case for covered paths. |

Implement and integrate in the project checkout on `main`. Build and restart the normal local roles as applicable, preserving the installed acquisition owner, Stop/Pause, settings, quota, reservations, holds and owner data. Use disposable PostgreSQL 16 and the existing replay provider. Use authorized ordinary acquisition only when a concrete source witness is needed under the current configured limits. A retained or controlled replay can complete local engineering after the original kickoff. Report any missing natural witness and the claim it limits. [Development workflow](../development.md) · [Affected verification and release](../CI.md)

Close the work with the exact integrated revision and runtime identity, before/after screenshot and row counts, the membership and valuation dispositions with denominators, exact evidence links and reproducible commands, test results and the next genuine operating observation if needed. Include an independent review of affected financial joins and the two original journeys. A confirmed false merge, changed frozen decision/grade, missing original price evidence, or duplicate future decision blocks completion until repaired. Pushing `main` can deploy, so keep this assignment local unless release of the integrated change is separately authorized. Keep hosted checks and owner acceptance identified by their own evidence. [Operational queue](phase2-20261122/queue.md) · [Product tracker](../design/redesign-delivery.md)

## Integrated local evidence

The sole `main` checkout carries `723d98963e95d37ec2d2aced9f80ebcd875f12ff`. The normal local web role at port 8786 serves the frontend from that checkout. Schema 153 stores pending identity changes and the checked alias-policy revision. The existing local PostgreSQL 14 database is the owner workspace. Disposable PostgreSQL 16 is the qualification database. The local collector remains inactive under the hosted acquisition-owner marker. Hosted web, collector and archive were read back healthy at `71e1a2f61fa4d1e57b0a1a56b24a174ef6dcc30c`. [Local runtime witness](../../.local/pregame-occurrence-20261218/local-after-restart.json)

### Source admission and Games

| Adjudicated matchup | Baseline Upcoming rows | Integrated Upcoming rows | Exact members in replay |
| --- | ---: | ---: | --- |
| Cincinnati–Alabama | 6 | 1 | SportsGameOdds, Novig, all three Kalshi family IDs, Polymarket US |
| Colorado State–Nevada | 2 | 1 | SportsGameOdds and one Novig event, including the older unmatched spread head |
| Loyola Chicago–Florida Atlantic | Control | 1 | Verified SportsGameOdds roles and retained alias evidence |
| Piedmont–Charleston Southern | Control | 1 | SportsGameOdds source-only occurrence and its prices |

The schedule reader chooses membership before search and paging. Detail hydrates by provider, event ID, source kickoff and league. An earlier URL for a venue member opens its verified group at the original member start. The same venue event ID at two starts returns two inspectable occurrences, and a URL without a start reports ambiguity. Browser replay checked 390 px and 1280 px, equivalent full-name and shorthand searches, Game detail, exact Math and Original, and the Markets schedule. Existing selected tests cover paging, price-filtered counts, partial reads, History, Follow, T−10 and Experiment participation. Passive reads returned zero provider requests and scheduled calculations. [Replay fixture](../../tests/fixtures/pregame-occurrence-20261218.json) · [Exact baseline reader comparison](../../test-results/pregame-matching-20261218/baseline-and-timing/reader-comparison.json)

The host retained the original SportsGameOdds frames, 2,247 as-of full-game reference rows across the four games and one native snapshot at or before the original read clock. The other native heads were retained later. The replay preserves source event, subject and offer IDs, and labels reconstructed depth, fee and quote-clock inputs. Cincinnati's displayed +488 Novig moneyline stays on Cincinnati and Colorado State's +106 spread stays on Colorado State +4.5. The older Colorado State spread remains in the evidence as a head with no eligible replay price. The Cincinnati Kalshi spread and total had 62 and 38 unknown-main heads at the hosted read. The original summary cells were blank for those venue-local rows because they lacked verified main lines. The grouped detail keeps eligible unknown-line prices in its unclassified section and keeps sportsbook market lines available separately. [Hosted before read](../../.local/pregame-occurrence-20261218/hosted-games.md) · [Offer-by-offer replay dispositions](../../.local/pregame-occurrence-20261218/analysis.json)

### Reference, market and paper evidence

The original-clock reference replay used the 356 Cincinnati offer identities still retained after the incident and sportsbook observations available by 18:49:12 UTC. It applied the adjudicated ordered team mappings. It found an exact reference for **332 of 356**. Eighteen had no complete exact pair and six failed the two-trusted-book requirement. No original-clock native book revision for those 356 heads remained in the working snapshot store, and the retained receipt audit had no exact record for the three reported snapshot revisions. This limits the original-clock count of offers with every valuation input. The hosted observation established zero stored EV at the time. Colorado State's later-retained 72 offer identities found 12 exact references at the original reference clock, with 22 exact-pair misses and 38 two-book misses. The hosted read established five stored EV heads for its original population. [Retained reference analysis](../../.local/pregame-occurrence-20261218/analysis.json) · [Receipt coverage](../../.local/pregame-occurrence-20261218/receipt-coverage.json)

A separate later-clock replay used the retained Cincinnati books and references at 19:29:59.900 UTC. It applied the existing $25 posted-price budget and enabled the existing retained fee terms. **291 of 356** produced a modeled valuation. Forty-one had an exact reference and best-level purchase depth below $25. Eighteen lacked an exact pair and six failed the two-book requirement. This is a counterfactual calculation over retained later inputs. No historical EV, grade or paper decision was rewritten. [Later-clock offer dispositions](../../.local/pregame-occurrence-20261218/later-qualification.json)

The independent arithmetic check recomputed the recovered fixture offer from the raw BetMGM prices. Cincinnati +450 and Alabama −600 imply 2/11 and 6/7 before removing vig. Normalizing Cincinnati’s probability gives 7/40. A native ask of 17/100 gives EV of 1/34, or +2.94%, on the fee-excluded fixture basis. The check recomputed all four trusted book pairs and checked reciprocal outcome IDs, opponent orientation, exact event/start, period and offer revision. The retained fee-on replay uses a different basis described above. The PostgreSQL checks exercise an alias change with unchanged source quote revisions, a late catalog subject-role proof, repeated publication, persisted work across connections, exact reference withdrawal and an identity conflict while the original book stays available. [Independent evidence calculation](../../.local/pregame-occurrence-20261218/financial-crosscheck.json)

The Novig paper replay checked the original freeze, exact source and schedule keys, grades, and the prior cutoff. A competing source-link name for the same native event and start could create no second decision. The paper owner checks the independently frozen native occurrence under a per-event transaction lock. The retained historical paper query found three recorded passes each for Cincinnati, Loyola Chicago and Piedmont and no Colorado State row. Those records establish the saved dispositions. They provide no estimate of trades missed, profit impact or improved forecasting. [Paper replay](../../tests/test_paper_first_decision_wave_sql.py) · [Retained source and paper census](../../.local/pregame-occurrence-20261218/history.json)

### Retained pregame census

The bounded census spans the 72-hour upcoming horizon from the original observation. It contains 53 recoverable SportsGameOdds frames at the observation clock and 264 native source event/start records retained later, for 317 source records with the clocks reported in the evidence. Variants count distinct label and typed-ID pairs within each provider and league. Stored canonical role evidence is accepted where the corresponding native catalog was retained. Zero ambiguous or conflicting variants were observed in this retained census. The controlled challenge corpus exercises both outcomes and produced zero false joins. Two false splits were confirmed among the four explicitly adjudicated games. The rest of the slate is unadjudicated. Full-game moneyline, spread and total denominators by source and league are in the machine-readable report. There were zero retained NFL, MLB or ProphetX native occurrences in this window. NFL and MLB shorthand and the MLB doubleheader guard were exercised with controlled evidence. [Census and family counts](../../.local/pregame-occurrence-20261218/analysis.json)

| Provider | League | Observed | Verified | Ambiguous | Unresolved | Conflicting |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Kalshi | NBA | 24 | 24 | 0 | 0 | 0 |
| Kalshi | NCAAB | 58 | 58 | 0 | 0 | 0 |
| Kalshi | NCAAF | 2 | 2 | 0 | 0 | 0 |
| Kalshi | NHL | 18 | 18 | 0 | 0 | 0 |
| Novig | NBA | 24 | 24 | 0 | 0 | 0 |
| Novig | NCAAB | 94 | 23 | 0 | 71 | 0 |
| Novig | NCAAF | 6 | 3 | 0 | 3 | 0 |
| Novig | NHL | 18 | 18 | 0 | 0 | 0 |
| Polymarket US | NBA | 24 | 24 | 0 | 0 | 0 |
| Polymarket US | NCAAB | 48 | 48 | 0 | 0 | 0 |
| Polymarket US | NCAAF | 2 | 2 | 0 | 0 | 0 |
| Polymarket US | NHL | 18 | 18 | 0 | 0 | 0 |
| SportsGameOdds | NBA | 24 | 24 | 0 | 0 | 0 |
| SportsGameOdds | NCAAB | 64 | 57 | 0 | 7 | 0 |
| SportsGameOdds | NCAAF | 4 | 2 | 0 | 2 | 0 |
| SportsGameOdds | NHL | 14 | 14 | 0 | 0 | 0 |

### Follow-up on the 6:30 p.m. NCAAB slate

The owner screenshot showed two Binghamton–Niagara entries and five New
Haven–Stony Brook entries. The hosted 3:14:56 p.m. Eastern capture reproduced
all seven on `71e1a2f61fa4d1e57b0a1a56b24a174ef6dcc30c`. The prior local
candidate grouped Binghamton into one entry and left three New Haven
entries when replayed with the retained catalog. The follow-up local
candidate `0bc966716fa9e6868a4c4f68ebed4024ee245d93` groups each matchup
into one Games entry and one Markets schedule entry. The normal local app
role serves the candidate on port 8786. The acquisition-owner marker and
local runtime controls retained their before-and-after values.
[Hosted capture](../../.local/pregame-occurrence-20261218/follow-up/retained.json) · [Local probe before the follow-up](../../.local/pregame-occurrence-20261218/follow-up/membership-probe.json) · [Local runtime](../../.local/pregame-occurrence-20261218/follow-up/local-after.json)

SportsGameOdds listed New Haven–Stony Brook at 6:31. The independently
linked Novig event `01a27c0e-5531-72e3-829e-790c4e06396d` had offer heads
at 6:30 and 6:31 with the same ordered subject IDs. The catalog at 6:30
also retained the paired spread outcome links from the 6:31 SportsGameOdds
frame. Both exact observations now sit under one schedule entry. Each
offer keeps its own source ID and kickoff. Both exact legacy start links
open the same detail. A third clock, contradictory subjects, a replacement,
an MLB clock disagreement or a witness beyond 15 minutes cannot use this
proof. The paper cutoff still uses the earlier confirmed kickoff while
the exact sportsbook schedule keeps its 6:31 source key.
[Archived frame clocks](../../.local/pregame-occurrence-20261218/follow-up/clock-witness.json) · [Linker and cutoff controls](../../tests/test_pregame_occurrence.py)

The two-matchup capture contains 498 active offer heads across 11 distinct
native event/start tuples and two SportsGameOdds anchors. There were 427
heads with an observed ask and 17 with stored EV at capture. An as-of
reference replay under the repaired occurrence rule found 56 exact
references, 364 missing exact pairs, 10 failures to find a second trusted
book and 68 Kalshi heads without a financial occurrence match. These are
reference dispositions. Liquidity, fees and source freshness separately
determine whether a valuation can publish. The 38 older New Haven Novig
heads at 6:31 had no asks in the capture. Kalshi's New Haven +1150 stays
inspectable with EV unavailable because its membership is supported only
by ordered roles and nearby schedule evidence. Markets ranked summary
prices and Game detail retained the exact native prices and alternate lines
supported by each source.
[Adjudicated source members and offer dispositions](../../.local/pregame-occurrence-20261218/follow-up/adjudicated.json)

The disposable SQL replay uses 15 representative offers with retained
top asks and quantities, a subset of sportsbook pairs, and controlled
receipt clocks, depth shape, fee and settlement metadata. Browser
verification shifts both source kickoffs by the same interval. A
catalog-only kickoff correction recovered the Stony Brook Novig moneyline
at −1329, kept its book unchanged, and updated its valuation once. The
independent arithmetic check uses BetMGM −2000/+950 to get 10/11 for Stony
Brook after removing vig. DraftKings −1520/+980 gives 152/167. The lower fair
probability and the 93/100 ask imply −23/1023 gross EV before fees. This
calculation describes the tested inputs. It supplies no historical paper
impact. Browser replay checked both name forms, both viewports, schedule
membership and byte-identical repeated Original exports for the retained
offer IDs. Passive reads made zero provider requests and scheduled zero
calculations. Exact-candidate preflight passed 561 portable tests,
158 PostgreSQL tests and 67 Chromium tests, plus 63 subtests across the
lanes. The normal signed-in system replay passed in 22.65 seconds.
[Retained fixture](../../tests/fixtures/pregame-occurrence-screen-splits-20261218.json) · [Replay assertions](../../tests/test_pregame_occurrence_sql.py) · [Signed-in browser evidence](../../test-results/fast-browser/1797625589675737000/browser/incident-browser-evidence.json) · [Preflight result](../../test-results/fast-browser/1797625589675737000/metrics.json)

### Authorized hosted release

The guarded release finished at 3:50 p.m. Eastern on December 18. Web,
collector and archive report `0bc966716fa9e6868a4c4f68ebed4024ee245d93`,
all healthy. Migrations 152 and 153 applied after the 1,339,570,680-byte
pre-migration backup. The installed image reports zero pending migrations.
The first guarded run stopped on a storage lock-timeout test. The same
test then passed on the unchanged revision in CI and disposable PostgreSQL.
The push run separately hit a transient GHCR `unknown blob` during publication.
The guarded retry published and scanned all three exact digests. The server
first rejected the request on its installed v1 protocol. The documented
bootstrap installed the checksum-matched v2 guard and restored the restricted
SSH key before the final handoff of the same digests.
[Passing deployment](https://github.com/dock108dev/predict/actions/runs/50382434991/attempts/3) · [Runtime and digests](../../.local/pregame-occurrence-20261218/hosted-release/runtime-after.txt)

The signed-in hosted Games and Markets schedule showed one Colorado
State–Nevada, one Binghamton–Niagara and one New Haven–Stony Brook at
phone and desktop widths. Each shorthand and full-name search opened its
same canonical game. Colorado State +4.5 retained offer `fd9b9802…446a`.
The hosted quote was +102 at verification and the retained incident replay
was +106. Both Novig New Haven source-start links opened the grouped detail.
After the ordinary collector resumed, the same Novig Stony Brook offer
`6da3c334…0e5c` had a current BetMGM reference and −2.45% EV at −1329.
The native confirmation advanced during this live observation. The
catalog-only, unchanged-book recovery remains established by the SQL
replay. Kalshi New Haven +1150 stayed inspectable with no exact sportsbook
match. Passive hosted Games reads returned zero provider requests and zero
scheduled calculations. Cincinnati had already kicked off by release, so
its pregame verification remains the retained replay.
[Hosted page read](../../.local/pregame-occurrence-20261218/hosted-release/passive-after.json) · [Exact member and alias readback](../../.local/pregame-occurrence-20261218/hosted-release/detail-after.json) · [Live offer readback](../../.local/pregame-occurrence-20261218/hosted-release/heads-reconciled.json)

Before and after fingerprints matched for 444 frozen decisions, 20 grades
and all three active campaign configurations. Dispatch and Stop/Pause
values matched. Two exact hosted Originals remained byte-identical. The
superseded Polymarket Under 127.5 revision `78112524…f431` had already rotated
out by the pre-migration backup. Its exact price was present on the current
offer and its original export was recovered byte for byte from the earlier
hosted capture. The recovery SHA-256 matched the earlier hosted Original.
[Frozen record comparison](../../.local/pregame-occurrence-20261218/hosted-release/integrity-comparison.json) · [Recovered Original checksum](../../.local/pregame-occurrence-20261218/hosted-release/original-recovery.json)

### Reproduce

Use the standard PostgreSQL 16 harness. The first command tests the incident at the saved clock. The second drives the normal collector, owner proxy and Chromium, then checks both 390 px and desktop incident routes with the replay clock shifted into the active pregame window. The browser artifacts include byte-comparison SHA-256 digests for exact Original downloads, rendered views and both runtime processes. One system replay runs to its assertions for reprice, web replacement, withdrawal and signed-in readback. These checks establish local behavior, with no live receipt-latency claim.

```sh
.venv/bin/python scripts/ci/postgres.py --pg-config /opt/homebrew/opt/postgresql@16/bin/pg_config \
  --report-dir "$(mktemp -d)" --tests tests/test_pregame_occurrence_sql.py
.venv/bin/python scripts/ci/postgres.py --pg-config /opt/homebrew/opt/postgresql@16/bin/pg_config \
  --report-dir "$(mktemp -d)" --tests browser_tests/test_system_replay.py::test_sgo_source_to_screen
```

The local comparison runs both readers against the same disposable database and reports medians after one warmup. The incident slate contains four verified games and nine native heads. The busy schedule adds 96 schedule-only records with distinct starts. Median schedule read time was 14.6 → 20.4 ms on the incident slate and 16.9 → 21.3 ms on the busy schedule. With an odds bound the corresponding medians were 14.6 → 17.0 ms and 17.0 → 28.5 ms. Verification uses a page-sized venue lookup unless the odds filter requires pricing all matching groups. These measure local SQL and application read time. [Timings and counts](../../test-results/pregame-matching-20261218/baseline-and-timing/reader-comparison.json)

An initial affected browser run caught an inconsistent league on one of the busy fixture's cloned offer heads. The schedule now takes league from admitted event evidence and price hydration includes league alongside the source tuple. The same busy replay then preserved the NBA offer through the Games, Dashboard and Follow reprice and withdrawal. The successive-start SQL replay also proves that two offers with one reused native ID keep their prices with their own starts. [Busy delivery and exact-start regressions](../../test-results/pregame-matching-20261218/busy-delivery-repair/junit.xml)

The baseline screenshots render the baseline reader's captured response in the Games shell. The operating before evidence is the hosted server read at the original pregame clock. [Cincinnati baseline, 390 px](../../test-results/pregame-matching-20261218/baseline-and-timing/baseline-NCAAF-390.png) · [Colorado State baseline, 390 px](../../test-results/pregame-matching-20261218/baseline-and-timing/baseline-NCAAB-390.png)

Affected preflight passed on the exact candidate with **721 portable, 197 PostgreSQL 16 and 73 Chromium cases**, plus their recorded subtests, with zero failures or skips. It validated the standard signed-in source-to-screen case in 20.692 seconds. Both incident viewports downloaded the same exact Original bytes with SHA-256 `36df095af06ee3b5a5f914a59add80e920db8a07b962fcafdcc440489051e4cb`. The source-to-screen replay exercised the collector through receipt admission, reprice, withdrawal and web replacement. The owner database health check is separate and remains a passive read with zero upcoming rows under the saved acquisition configuration. [Affected preflight manifest](../../test-results/fast-browser/1797624189297648000/metrics.json) · [System replay](../../test-results/fast-browser/1797624189297648000/browser/system-replay.json) · [Cincinnati detail, 390 px](../../test-results/fast-browser/1797624189297648000/browser/incident-390-1XWtSb9uoALdAIYB0bWe.png) · [Colorado State detail, desktop](../../test-results/fast-browser/1797624189297648000/browser/incident-1280-egSmJ7pt4Ymg0zFOCQge.png) · [Markets schedule, desktop](../../test-results/fast-browser/1797624189297648000/browser/incident-markets-1280.png)

## Follow-up on the 8:31 p.m. Games and Markets screens

The Games paste contained 16 visible entries and three confirmed duplicate
games. The retained ordered source evidence reproduced the distinct provider
records for Pepperdine–Montana, Iowa State–Missouri State and
Mercyhurst–St. Bonaventure. The Montana and Mercyhurst splits arose from
unresolved SportsGameOdds team IDs. The provider IDs and labels now resolve
under the existing season-scoped registry and the ordinary identity refresh
can reconcile stored upcoming heads. [Montana Athletics](https://gogriz.com/news/2026/12/17/mens-basketball-montana-welcomes-pepperdine-to-start-four-game-homestand)

Iowa State's schedule confirmed a neutral-site game in Kansas City. Kalshi's
structured schedule used the opposite team order for the same kickoff.
The exact schedule review accepts its three market families in the same
Games group and labels the matchup “vs”. An audit of 120 upcoming groups
found the same symptom for George Mason–Towson, Gonzaga–Michigan State and
George Washington–San Francisco. The schools confirmed the sites and game
times, and the retained Kalshi milestones identified the source events.
Michigan State and George Washington also required season-scoped
SportsGameOdds aliases. The recorded provider roles,
selection IDs and quote revisions retain their original values. The
sportsbook valuation linker still requires its own ordered-role proof.
[Official game preview](https://cyclones.com/news/2026/12/17/mens-basketball-primer-iowa-state-vs-missouri-state)
[George Mason schedule](https://gomason.com/news/2026/8/24/mens-basketball-patriots-to-take-on-towson-december-19-in-the-charm-city.aspx)
[Michigan State schedule](https://msuspartans.com/news/2026/12/18/mens-basketball-no-4-michigan-state-plays-gonzaga-on-saturday-in-the-acrisure-classic-in-palm-springs)
[George Washington schedule](https://gwsports.com/news/2026/12/18/mens-basketball-mens-basketball-takes-aim-at-san-francisco-no-18-utah-state-in-final-non-conference-matchup)
[Retained regression](../../tests/fixtures/pregame-occurrence-evening-20261218.json)

Games now shows up to one quote per side on a single main number per family.
A sportsbook quote can supply a missing side on that exact number and carries
its source. Detail keeps the other numbers and exact price evidence available.
Markets derives a line's role from complete sportsbook pairs when the venue
omits the role. An explicit primary line at a book is evidence even when the
book chosen for fair odds marked that number as alternate. A line can remain
unlabeled when the evidence is incomplete. Routine board and quote freshness
indicators appear after five minutes. The shorter Saved EV link retains the
exact calculation. Source failures and actual board unavailability remain
visible.

Revision `f884f35c6c6e0df0f4dd3295ab33ca8f0397f35a` was built and restarted
in the local app at port 8786 on schema 154, with acquisition still owned by
the hosted collector. All six reviewed splits converged in the retained
regression. PostgreSQL 16 passed 73 related checks and 43 subtests. The
Markets and Games browser checks passed 41 cases, including the five-minute
boundary at phone and desktop widths and preservation of the exact saved
Games URL. The guarded release's first run caught an obsolete “Last
calculated EV” assertion in the process-level replay. The replay passed
locally with the “Saved EV” assertion. Before deployment, a read-only run
of the candidate over working hosted tables returned 97 upcoming NCAAB
groups with no pairs sharing the same start and known canonical teams.
Five reviewed games were still upcoming at that read. The Pepperdine
regression uses retained pregame facts.
[Candidate slate](../../.local/pregame-occurrence-20261218/follow-up/evening-final-candidate.json)
[Release](https://github.com/dock108dev/predict/actions/runs/50431881329)

The guarded release installed the candidate on healthy hosted web,
collector and archive roles. Signed-in Chrome showed both Main line and
Alternate, suppressed the recent board-update notice and displayed one
Mercyhurst–St. Bonaventure game. Its two spread prices shared 15.5, and
Mercyhurst +15.5 opened the original Polymarket calculation. The first
Games search hit its four-second schedule statement limit, and a later
read-only request reproduced the failure.

The query plan showed repeated extraction of sportsbook event status
across 11,910 native offer heads. It also parsed large stored frames for
events already represented in the working schedule. Revision
`7043c475bc4c3bcbf7f8a389377ad99e6f9225fc` materializes the schedule
authority once per source event and filters covered frames before reading
their contents. Running the two implementations in the same read-only
hosted transaction returned identical data for **113 games and 338 members**.
The complete schedule read took 3,765 ms before the change and 680 ms
with the candidate. PostgreSQL tests passed 51 cases and 11 subtests.
[Same-snapshot read](../../.local/pregame-occurrence-20261218/follow-up/same-snapshot-slate.json)
[Schedule read release](https://github.com/dock108dev/predict/actions/runs/50433033756)

The final revision is healthy on hosted web, collector and archive. After
the release, all-sports Games searches for Mercyhurst, the reversed
Michigan State–Gonzaga title and George Washington each returned one game
with prices in 0.91–1.90 seconds and zero provider requests. Signed-in
Chrome also showed the single Mercyhurst row with both exact 15.5 sides
and both 135.5 total sides after a normal price refresh.
[Hosted searches](../../.local/pregame-occurrence-20261218/follow-up/games-speed-hosted.json)
