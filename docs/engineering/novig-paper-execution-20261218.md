# Automatic Novig Paper execution for Win $25

Historical assignment. For current scope and installed state, follow the
[engineering handoff](../development.md#engineering-handoff).

Paths under `.local/` and `test-results/` refer to evidence retained in the
original checkout. These records are optional and private.

December 18, 2026. Owner decision is full size or skip. Engineering starts in the sole `main` checkout at `0bc966716fa9e6868a4c4f68ebed4024ee245d93`, the verified hosted matching release. Recheck the exact served revision, schema, runtime controls and saved experiment expiry before starting.

## Scope and evidence

- Wire the already-running **Novig · Final 10 Minutes · Win $25 baseline**, campaign `2a43aff6ce9bd211f49e94174809a0860a7dacd081c9dbb3f506b8df4617c218`, policy `novig-final-ten-minutes-1`, variant `win_25`. Hosted readback on December 18 showed it active through December 22 at 6:27:10.592577 p.m. Eastern. Preserve its T−10 window, strictly-above-3% after-fee EV rule, full-game moneyline/spread/total scope, odds bounds and one trade per game. The $25 target is net win, with stake and fees determined by the exact quote. The original study, other variants and disarmed Novig Live configuration keep their existing policies and evidence.
- The existing hosted Paper key performed a fresh signed read of the saved one-contract fill on December 18 at 4:13:45 p.m. Eastern. The CLI smoke and durable intent/order/fill ledger are already present. The experiment decision writer currently commits modeled tickets without driving that execution lifecycle. [Connection and smoke](../configuration.md#novig-paper-execution) · [Commit path](../../app/research/paper_board.py#L491) · [Execution framework](../../app/research/execution_framework.py#L287)
- A December 18 public catalog probe for the following 12 hours found 72 Paper/Production events sharing league, Sportradar game ID and start. All 72 had distinct Novig event IDs. Colorado State +4.5 had different market and outcome IDs and book levels on the two hosts. An exact Paper identity and executable Paper book are separate prerequisites. [Novig environments](https://docs.novig.com/api/environments) · [Novig event catalog](https://docs.novig.com/api-reference/catalog/list-events)

## Implementation

1. **Connect the existing decision to execution.** Add a campaign-scoped Paper activation with a durable from-time. Commit or authoritatively consume one durable work item per newly committed qualifying `win_25` trade after activation. Key the work by exact frozen ticket/decision and candidate campaign occurrence, keep uniqueness across restarts and configuration edits, and use recovery for a missed wake-up. Exclude historic tickets, passes and the other variants. Use the existing decision writer, execution ledger and Paper credential boundary. Keep network calls outside the decision transaction. Use a separate Paper control from the disarmed Live preview.
2. **Resolve, price and size on Paper.** Revalidate the exact linked occurrence, teams, ordered roles, schedule, family, period, side, signed line and payoff/settlement terms, then use the Paper event, market and outcome IDs and a fresh Paper book and fee schedule. Use the exact still-eligible frozen probability/reference basis. Recheck the campaign's EV threshold at the proposed limit. Size whole native contracts to a conservative $25 net win at the worst permitted price and fees, including fragmented fill rounding. Require enough eligible depth and use the frozen all-in commitment as the first per-order spending ceiling, with stricter configured limits taking precedence. Record the observed terms and explicit skip reason when a prerequisite fails.
3. **Dispatch a bounded fill-or-kill limit order.** Extend the existing adapter and persisted order contract to carry `FOK` for automation while preserving existing smoke behavior. Novig supports `FOK`; its `ttl` field belongs to other order types. Enforce the local deadline before the POST using the earliest applicable campaign expiry, Stop, confirmed sporting/venue cutoff and quote/reference deadline. Recheck schedule version and source state. Reject insufficient-size/no-cross before dispatch when visible. Let the exchange enforce all-or-none if the book moves. Paper signing and transport stay scoped to `https://api.paper.novig.com`. [Novig order API](https://docs.novig.com/api-reference/execution/place-an-order) · [Order lifecycle](https://docs.novig.com/api/concepts/order-lifecycle)
4. **Reconcile and surface the real result.** An HTTP acceptance is queued. Claim submission durably before I/O. Reconcile uncertain acknowledgements and restarts by exact account, intent/client ID, order and signed fills; repeating the client ID can place another order. Keep unresolved work visible and on hold under the existing Paper reconciliation guard. Persist fill IDs, units, price, total cost, fees and terminal state idempotently. Surface any inconsistent fill as a reconciliation exception with its actual recorded units and fees. Stop fences new sends and preserves read-only reconciliation for already-sent attempts. In Experiments show the original modeled ticket and the separate Paper order state, actual execution economics or skip/reject reason, with exact audit links. Passive reads only project committed evidence.

## Acceptance and handoff

- Exercise a qualifying future `win_25` decision through the real decision writer, committed work and Paper adapter to the normal Experiments view in disposable PostgreSQL 16 and authenticated Chromium at phone and desktop widths. Make the fixture's Paper IDs differ from Production IDs. Prove full-size fill, no-fill after a depth race, wrong side/line/period, insufficient depth, excessive all-in cost, stale evidence, and unsupported mapping. Keep exact original ID, side, line and digest.
- Cover concurrent workers, restart before and after dispatch, a lost acceptance followed by a signed fill, duplicate fill delivery, Stop and expiry at the send boundary, no backfill, and absence of sends for other variants. Verify exactly one POST per eligible intent and no POST for blocked rows. Reopen signed order and fill evidence before counting a fill. Preserve original decisions, grades, exports, collection controls, accounting and Novig Live state.
- Finish affected portable, PostgreSQL and browser checks and local role integration in the existing checkout. Use the existing guarded release for hosted delivery under its release authority. For installed verification, observe the first naturally qualifying Win $25 decision after activation through a terminal Paper disposition. A fill is a distinct witness from a correct skip or FOK reject. If the slate or saved expiry supplies no eligible fill, close the controlled engineering checks and record the exact missing hosted witness. Preserve the original expiry and use no retrospective orders.
- Update the operational queue with exact candidate, role identities, activation time, observed scope, test artifacts and counts for new Win $25 tickets, exact Paper mappings, executable limits, submitted orders, fills, skips/rejects and unresolved attempts. Include one exact ticket-to-order trace. Keep modeled P&L and Paper exchange economics separately identified. [Operational queue](phase2-20261122/queue.md) · [Product tracker](../design/redesign-delivery.md)


## Implementation and verification

The collector commits one execution work row with the frozen Win $25 ticket.
Activation and Stop serialize with that write. The work row identifies the
ticket and the verified match across schedule corrections. A background worker
in the web role consumes committed work and reuses the Paper credential and
execution ledger. It reopens signed catalog and depth receipts on Paper and
uses the exact retained sportsbook basis while it remains current.

The worker rounds the fee upward per contract at the highest fee in the
allowed price range, then sizes the order at the limit. An exchange acceptance
is provisional. Exact signed order and fill evidence determines the
disposition. The worker reconciles any uncertain claim without a repeat POST.
The control lives in Settings and the ticket result and export live in
Experiments. Local acquisition remains owned by the hosted collector.

The installed verification ends at the first naturally qualifying ticket's
Paper disposition or the campaign's original cutoff if no qualifying attempt
arrives. A skip or unfilled rejection qualifies as a disposition. The signed
fill witness remains a separate observation.

### Local integration

Candidate `20fe74be168306850a1f219b5721c98a7fb0b070` was built as a wheel
with the web worker, migration 154 and browser assets. The existing local
web process restarted on port 8786 at 4:51 p.m. Eastern and serves the candidate
on the retained PostgreSQL 14 owner database. Schema 154 is applied. The local
collector stays inactive under the saved hosted ownership marker, whose
digest and acquisition controls matched the baseline.

Disposable PostgreSQL 16 checks passed the affected T−10, execution,
Settings and Experiments flows. The candidate-specific follow-up passed 20
checks and seven subtests, including a signed-in 390 px and desktop export
with the dedicated web and collector identities. The existing source-to-screen
system replay also passed through separate processes and the private proxy.
Portable, selector and asset checks passed. The evidence retains the earlier
failed migration, fixture and UI assertions and the passing reruns.

The controlled ticket
`dfc8fc3573d7ed5f6a3cd0bbe0f415a57659d6371dbc4ada36213b96d57834fd`
created intent `840a3c1c-5b77-5621-ac9f-612a76915c43` and one signed FOK
order `1986047d-7265-4c25-bc64-e8441dfb0d72`. The fixture verified 3,532
contracts at 28.5¢, $10.06620 cost, $0.21592 fee and $25.03788 net win if the
selection wins. The modeled ticket and the signed Paper export reopen
independently. [Controlled trace](../../test-results/novig-paper-automation/release-targets/ticket-to-order.json) ·
[390 px screen](../../test-results/novig-paper-automation/release-targets/novig-paper-390.png) ·
[Desktop screen](../../test-results/novig-paper-automation/release-targets/novig-paper-1360.png) ·
[Local role evidence](../../.local/novig-paper-automation-20261218/local-installed.json) ·
[Guarded schema release](https://github.com/dock108dev/predict/actions/runs/50395746630)

### Hosted deployment and activation

The guarded release installed the same revision on web, collector and archive
with schema 154. The candidate checks passed 437 portable, 90 PostgreSQL and
98 browser cases. The hosted source-to-screen replay took 31.717 seconds.
The guarded backup and migration completed and all three roles reported
healthy. [Release](https://github.com/dock108dev/predict/actions/runs/50395746630) ·
[Exact hosted roles and digests](../../.local/novig-paper-automation-20261218/hosted-roles.txt)

Activation was saved from signed-in Settings on December 18 at
5:01:01.407780 p.m. Eastern. The saved cutoff is December 22 at
6:27:10.592577 p.m. Eastern. Before-and-after fingerprints matched for all 150
retained decisions, 10 grades, 11 Originals, the campaign and the disarmed
Live configuration. Collection dispatch, Stop and source pauses matched the
baseline. [Installed integrity](../../.local/novig-paper-automation-20261218/hosted-integrity.json)

### Prospective hosted dispositions

Across 38 earlier closed windows the worker saw no qualifying ticket. The
first was Alabama State +9.5 at 8:20:07.461431 p.m. Eastern, ticket
`d710e5ba4fd57a16e6c09262ee999922a490e1c7f16d0c3a4ba6699e189d3d68`.
The worker recorded `paper_exact_market_unavailable` with no order. The
signed catalog recheck found the exact Paper selection at
`01a286e9-d7a2-76a3-b4ef-144f299f568f`. Both teams had different Novig
subject IDs across environments. The signed recheck book at 8:22:02.803688
p.m. Eastern had zero executable asks. The frozen ticket and recorded skip
remain the historical result.

Revision `b2699ef0a28505047ea540efbe409314ddeda552` added ordered team-label
comparison after the exact typed Sportradar event, league and kickoff are
verified. It still requires independent Paper home and away outcome anchors.
The read-only replay resolved the exact Alabama State outcome and reported
`paper_insufficient_depth` on the retained empty book. The guarded release
installed the correction. [Release](https://github.com/dock108dev/predict/actions/runs/50425246872) ·
[Retained Paper book](../../.local/novig-paper-automation-20261218/alabama-state-paper-depth.json) ·
[Corrected replay](../../.local/novig-paper-automation-20261218/alabama-state-corrected-readonly.json)

The next qualifying ticket, Weber State–UC Santa Barbara Under 149.5 at
8:55:43.484416 p.m. Eastern, resolved the exact Paper outcome through the
corrected role proof. The worker recorded `paper_ev_at_or_below_minimum`
against the signed Paper book. At 9:11:31 p.m. Eastern there were two
qualifying tickets, one exact Paper match by the running worker, zero
eligible full-size limits, two terminal skips, zero dispatches and zero
unresolved attempts. A naturally filled order remains unwitnessed. The
fixture above provides the complete ticket-to-signed-fill trace.
[Hosted disposition and counts](../../.local/novig-paper-automation-20261218/hosted-disposition-latest.json)

The 9:37:50 p.m. Eastern closeout includes Iowa State–Missouri State
Under 134.5 as the third qualifying ticket. The worker verified its Paper
market and again recorded `paper_ev_at_or_below_minimum`. The deployed
service showed three terminal skips and zero dispatches, fills or unresolved
attempts. Paper activation remains active through the saved cutoff.
[Closeout read](../../.local/novig-paper-automation-20261218/hosted-disposition-closeout.json)
