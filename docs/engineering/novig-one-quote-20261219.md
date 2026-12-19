# Novig Production quote through Win $25 and Paper

The normal Markets and Games quote uses Novig Production. Win $25 uses that
same revision and its retained SportsGameOdds inputs. Paper preflight checks
the exact Paper outcome, fee bound and available size against the approved
Production economics. Production reads are read-only. A Paper submission
uses the campaign's existing full-size fill-or-kill order.

## Baseline and reproduced cases

At 10:07 a.m. Eastern on December 19, `7043c475bc4c3bcbf7f8a389377ad99e6f9225fc`
was local `main` and the healthy hosted web, collector and archive revision.
Hosted and local schema were 154. Hosted dispatch was enabled with no Stop
or source pause, and Paper was active through December 22 at 6:27:10.592577
p.m. Eastern. Win $25 used the existing $25 net-win target, one trade per
game, T−10, and +3% exclusive after-fee threshold. The optional adverse
price-movement allowance was unset. The local collector had no configured
ownership and local dispatch was disabled.

- Nine of nine audited Markets and Games selections shared the working
  revision and posted price. Four preliminary Win $25 candidates remained
  in the observed screen past the original book deadline. Strict screening
  admitted zero. Fourteen of the 15 older recorded decisions used expired
  book receipts. A repeated read proved retained revision identity.
- Eastern Illinois–Northern Illinois Under 135.5 displayed +6.53% after
  fees with a stored 47¢ ask and frozen fair probability `5871/11542`.
  Independent Production was 49.5¢. With the frozen fair probability it
  fell to +2.76% before fees. Paper was 53.5¢ and −4.92% before fees, 0.260
  seconds from Production. This pair isolates the Production price change
  and the additional Paper price change. The sportsbook probability was held
  fixed. A later working snapshot with fresh reference pricing is a separate
  observation.
- For SFA–Montana State total 59.5, FanDuel marked its reciprocal Over/Under
  pair alternate and BetMGM marked its reciprocal pair main. The old
  first-book fallback treated the total as alternate in the experiment.
  The Games fallback accepted the verified main pair. Stonehill–Massachusetts
  spread had two supported main numbers. Caesars and DraftKings had 13.5.
  BetMGM and FanDuel had 12.5. The away handicap mirrors the home handicap
  with the opposite sign.

[Flow audit](novig-sgo-flow-audit-20261219.md) ·
[Paired observations](novig-quote-to-order-parity-20261219.md#broader-cohort-and-two-sided-spread-check) ·
[Active Paper controls](novig-paper-execution-20261218.md#hosted-deployment-and-activation)

## Measured adverse movement

Among 24 saved-to-fresh Production comparisons, 18 asks held, three rose
and three fell. Changes ranged from −1¢ to +2.5¢. Of 22 same-clock pairs,
Paper was more expensive in all 22. The median ask increase was 2.25¢.
An ask-only allowance of 0.5¢ would have admitted 0 of 22, 1¢ would have
admitted 2, and 2¢ would have admitted 11. These are price-band counts
before full-size depth, after-fee EV, cash and schedule checks. Three of
three exact historical Paper preflights were already below zero EV before
fees. The saved campaign retains zero adverse allowance.

With fair probability held fixed, two of the 22 pairs had enough displayed
Production best-ask depth for $25 net win and modeled after-fee EV above
+3% in the saved odds band. Moving the limit 1¢ would have allowed one of
those two through the Paper price, size and EV checks. That preflight was
+3.24% with the Paper fee bound. It exceeded the approved Production cash
commitment. Moving the limit 2¢ would also have admitted the other ask, but
its fee-bounded EV was −0.78%. Neither would have sent under the saved cash
and EV rules. This sensitivity uses the retained best-ask depth, a 0.03
fee coefficient and a conservative per-contract rounding bound on Paper.

A bounded follow-up read the seven upcoming wave moneylines twice at
15:38 UTC, around 82 minutes before kickoff. The HTTP observations were
4.885–5.016 seconds apart. The asks agreed on all seven and the top size
changed on two. Five second responses carried lower book sequences. The two
sequence-ordered checks both held their ask. The other five did not provide
book confirmation. Raw details are in
`.local/novig-one-quote-20261219/public-movement-baseline.json`.

Novig quotes and orders are environment-specific. An independent read of
the Production book provides a simulated sizing comparison. A signed Paper
reconciliation establishes actual play-money execution. Novig documents a
signed consensus endpoint for venue main evidence. The public counterpart
and unsigned route both returned 401. Signed Production read access was
unconfigured at the audited baseline, so the exact SGO fallback supplies
line role where admitted native role evidence is incomplete.
[Novig environments](https://docs.novig.com/api/environments) ·
[Novig odds screens](https://docs.novig.com/affiliates/odds-screens) ·
[Novig phase fee terms](https://docs.novig.com/api/concepts/fees)

## How the quote advances

The offer's current head still points to one immutable native snapshot.
Publication stores the Production source, exact identity, original book
revision and deadline, exact paired SGO inputs and attributed main role.
The shared read applies current withdrawal, schedule, Stop and source
checks and uses the earliest applicable clock. Display keeps the observed
odds and the recorded calculation when execution evidence ages out.

An unchanged SGO price can advance confirmation on a new exact source
receipt. For in-window main quotes that still have valid Novig depth, the
writer commits the new witness alongside the immutable quote revision.
The SGO update preserves the book and its finite expiry. The existing
working acquisition owner prioritizes linked near-T−10 turns that are
already due. The eligible protected exact SGO response can also advance the
working reference after its protected checkpoint is saved and the protected
lane is clear. Both use the original response clock and existing limits.

Win $25 freezes the full outcome and sportsbook pairing there, with the
approved buy limit, fee-inclusive effective price and net-win size. A Paper
worker reads the exact environment-specific outcome. It computes the
fee-bounded EV at every candidate limit it checks and keeps that evidence
on a skip. The final send uses the current authority and Paper receipt
deadlines with the schedule, Stop, spending and signed-order fences held.

## Controlled source-to-order verification

The authenticated disposable PostgreSQL and Chromium trace opens a 30¢
Production-style BOS −1.5 fixture with a 6,000-contract ask. Both Markets
and Games use the same revision, posted odds and fair probability.
FanDuel's reciprocal −110 and −110 imply 50% conditional win probability.
DraftKings' −130 and −110 imply a higher probability, so FanDuel supplies
the conservative selected-side estimate and both pairs remain frozen.

At the same ask, the $25 stake view could model only 6,000 contracts and
$18.378 debit including fees. The $25 net-win preview and Win $25 both
selected 3,604 contracts, $11.03905 debit and $25.00095 net win. The modeled
after-fee EV was `139619/220781` or 63.24% on the decisive-outcome basis.
The Paper fixture supported 3,532 contracts at a 28.5¢ FOK limit. Its signed
reconciliation recorded $10.28212 spent, including $0.21592 fees, and
$25.03788 net win if the selection wins. This signed transport was a
controlled fixture. A separate case with +8% displayed and −3.5% on Paper
records both EVs and sends zero orders. A worse ask with EV above +3% also
skips when it exceeds the approved price.

The proof can be rerun in the checkout with the existing browser harness.

```sh
.venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" \
  --tests browser_tests/test_novig_paper_week.py::NovigPaperAutomationBrowser::test_full_size_paper_order_preserves_original_and_exports_signed_fills
```

The report writes `ticket-to-order.json` and 390 px and 1360 px captures.
It includes the source book, full reference, committed revision, Markets and
Games responses, both sizing bases, frozen decision, order and signed result.

On candidate `46fd49da9ffbe502f8c6ff54c385eeff55f69635`, the retained trace
under `.local/novig-one-quote-20261219/installed-trace/` uses immutable
revision `6d7338c03ff544d777b8d7cc787b099c6cb0328978bef5947d4adb525e9810f1`.
Production fixture sequence 10 was received at 15:44:24.100685 UTC and
expired at 15:44:44.100685 UTC. The Paper receipt came 0.123 seconds after
the Production fixture receipt. Its FOK client ID is
`d39ae701-096c-5f70-8da3-290b35b203d6` and the controlled venue order is
`90bc4223-5ea7-4576-b097-60a796dcb6c3`. The case independently recomputes
the modeled EV as the fair probability times payout divided by the all-in
debit, minus one. The same authenticated page shows and exports a separate
negative-Paper-EV skip with no second POST.

The sequence regression test approves exact sequence 10, admits a later
catalog-only observation, then sees exact sequence 9 at the original price.
The send-time guard keeps both verified sequence numbers and records a skip
with zero POSTs. The same test verifies that the independently confirmed
catalog observation can still support a controlled fill at the approved
price. The final-candidate automation and browser run passed 19 tests and
9 subtests.

The package built successfully and local web restarted at
`http://127.0.0.1:8786` on the existing PostgreSQL 14 database at schema 154.
The health route returned `read_available=true` and the served Experiments
asset matched the candidate source. Local collector dispatch was already
off in the project owner database. The separate-role process replay uses
disposable PostgreSQL 16 and the hosted collector remains the acquisition
owner.
[Guarded delivery run](https://github.com/dock108dev/predict/actions/runs/50506576434)

## Installed checks

The guarded workflow passed 947 portable, 204 PostgreSQL and 95 Chromium
cases, including 47, 39 and six subtests respectively. The separate-role
source-to-screen replay took 27.223 seconds. Hosted web and collector started
at 15:50:53 UTC. Archive started at 15:51:09 UTC. All three reported healthy
on the exact candidate at schema 154. The readback matched all 198 prior
decisions, 15 price audit Originals, 10 grades, the campaign, the saved risk
configuration, and the collection controls. Paper remained active with the
original cutoff. The served screens showed the Novig list and exact game
detail at desktop and 390 px and the active Win $25 campaign at 390 px.

In the signed-in 390 px Games detail for Kansas–Ohio State, Ohio State +6.5
showed FanDuel fair +104 and recorded EV −7.73%. The hosted Markets view
showed the same fair odds and EV for its retained Novig price, with current
size unavailable. The exact same-revision assertion is in the controlled
trace because the ordinary hosted worktable can briefly serve an earlier
edition while a new source revision commits.

## On-demand Markets verification

The hosted Markets worktable at 16:18:51 UTC had 8,578 Novig rows. It showed
82 positive, 719 negative, one rounded to 0.00%, and 7,776 unavailable.
The read-only check selected one exact revision from each displayed sign.

| Selection | Markets EV at $25 stake | Fresh Production EV at $25 net win | Signed Paper EV at $25 net win |
| --- | ---: | ---: | ---: |
| Boston–New Jersey Over 8.5 | +5.19% | +5.1895% at 23¢ | −5.1629% at 25.5¢ |
| New Jersey +2.5 | −5.55% | −5.5494% at 88.5¢ | −7.1128% at 89.5¢ |
| Utah–Edmonton Under 6.5 | 0.00% | −0.002586% at 52.5¢ | −1.9397% at 53.5¢ |

The positive selection modeled 3,270 Production contracts and a $7.69474
debit including $0.17374 fees. Paper had 8,486 available against 3,383
required at its limit. Its $8.82963 debit included a $0.20298 fee bound.
The Paper EV was below the campaign minimum. Markets listed this selection
as an alternate at +335, outside the campaign's main-line and odds rules.
Utah–Edmonton rounded to
0.00% on the dashboard, with exact $25-stake EV of −0.002557%. Dayton–Liberty
Over 139.5 was readable at −111 and had fewer than two exact SGO pairs, so
its EV was unavailable.

The first independent Production reads followed the dashboard sample by
46.67–46.71 seconds. Paper followed by 2.128–2.365 seconds. The three
sized comparisons hold each saved fair probability fixed. Each saved SGO
execution deadline had passed. These are signed Paper reads and simulated
Production and Paper sizing checks. The comparison wrote zero decisions
and sent zero orders.

In Markets open a Novig selection and choose **Evidence → View market
history → Export this exact observation**. For a row labeled **Saved EV**,
open its Saved EV evidence link to pin the revision that supplied that
number. Run the verifier against one or several downloaded exports. Pass
`--stake` for a custom Markets stake. The report always shows the stake
basis beside the separate $25-net-win check.

```sh
.venv/bin/python -m app.research.novig_quote_check --export predict-market-evidence.json
```

The local command reads Production. The hosted web role also has the
scoped Paper signing key. The same command accepts the exact evidence URL
when run against the database holding that revision. The exported-input
mode also works after the local working rows rotate. An export cannot
provide a live SGO reference check by itself. The saved reference and
both independent book receipts remain separate fields in the report.
The database path opens a read-only transaction and reports the working
revision and current authority alongside the saved calculation. A batch
reports each exact input even when it is below the campaign floor or
lacks a reference. Production and signed Paper book reads run together
and hold the saved sportsbook probability fixed. The verifier can run
at any pregame time. It creates zero campaign decisions and sends zero
orders.

```sh
ssh hetzner 'docker exec -i predict-web-1 python -m app.research.novig_quote_check --export /dev/stdin' \
  < predict-market-evidence.json
```

Artifacts `current-board-check.json` and `ready-exports/` are under
`.local/novig-one-quote-20261219/`.

The on-demand verifier is in `fdda4cb0b3f85bc6093dc893eb4fe1b61a808d0c`.
The local package built and the restarted web returned HTTP 200 on
`/api/health` with `read_available=true`. The focused PostgreSQL and
Chromium run passed 24 tests and nine subtests. The SQL check reopens
positive, exact zero and negative dashboard revisions in one read-only
run. The signed transport test checks the same three signs with five
GETs and zero POSTs for each input.
The guarded release passed 349 portable, 18 PostgreSQL and 22 Chromium
tests, with 26 portable and nine PostgreSQL subtests. The separate-role
source-to-screen replay passed in 39.933 seconds. Hosted web and collector
started at 16:27:46 UTC, and archive started at 16:28:04 UTC. All three
reported healthy at the exact verifier revision and schema 154.
[Verifier release workflow](https://github.com/dock108dev/predict/actions/runs/50510666931)

At 16:29 UTC the installed verifier reopened the unavailable reference
example by exact link and read both signed Paper and public Production
books 1.515 seconds apart. EV remained unavailable. Three numeric
observations from 16:18 UTC had already rotated out of working retention.
The linked input returned that specific reason for each. Save the exact
export when the check needs to survive working-store rotation.

The same installed command reopened all three numeric observations from
their exports. It reproduced their displayed signs and returned paired
Production and signed Paper book receipts for each, with 0.369–0.918
seconds of skew. The book prices and fee-bounded EVs agreed with the
16:18 comparison. Paper depth on the positive example was now 8,285
contracts against 3,383 required. `verifier-hosted-final.jsonl` and
`verifier-hosted-export-final.jsonl` retain the two installed checks.
The earlier full worktable supplies the census for this handoff. Two
bounded follow-up reads on the final release timed out before returning a
new census. `board-finite-summary.json` retains the earlier counts and
both timeout receipts. The three installed exact export checks completed.

## Verify from Markets

On desktop, **Verify** on a Novig row opens the quote panel and runs the
check. On a phone, open the quote and choose **Verify quote**. The result
shows the exact recorded revision, Markets stake and available prices or
sizing from both books. The separate $25 net-win models use the recorded
sportsbook fair odds. The check supports every displayed EV sign and a
quote without a saved calculation.

The owner-authenticated endpoint reads working evidence for that exact
offer and revision. An identical in-flight request shares one check. The
Paper adapter only makes signed catalog GETs and rejects expired evidence.
Opening Markets does not check any venue. The result never creates an
experiment decision, reservation or order. If the older Saved EV revision
has already rotated out, **Verify current quote** explicitly checks the
current row instead.

The local app runs `b8db3438739a46275ce33d8a1ef2ad2e07b5041f`. Its package
built and its health and verification assets were read from the restarted
web process. The signed-in Chromium and disposable PostgreSQL test covered
+11.11%, 0.00% and −9.09% at 1360 px and 390 px. The negative fixture
reopens its exact Production line and reports unavailable when Paper only
offers the wrong line. It checks the displayed stake, the exact saved
revision, no provider POSTs and unchanged paper records. The guarded release
passed 401 portable, 21 PostgreSQL and 77 Chromium cases. Its independent
source-to-screen replay passed in 35.198 seconds.
[Guarded dashboard release](https://github.com/dock108dev/predict/actions/runs/50512679490)

The guarded workflow installed that exact revision on healthy hosted web,
collector and archive. In the signed-in Markets dashboard at 16:51 UTC I
clicked **Verify** on Utah–Edmonton Under 6.5, revision
`f74182151d58b23757391b20933080cf1143f382cd6fd0cb2c899dc9a5b5e6b4`.
Markets showed −2.02% EV at $25 stake and a 52.5¢ ask. Independent
Production confirmed 52.5¢ and −2.02% EV on $25 net win. Paper showed
500 contracts at 53.5¢. The modeled full size required a 54¢ limit,
$30.31 including the conservative fee bound, and −4.79% EV. The receipt
skew was 0.846 seconds and the result said Paper exceeded the recorded
limit. The Verify panel finished normally and remained open in Markets.
The before and after read-only snapshots matched campaign control, risk and
decision counts. Order intents, dispatches and fills stayed at zero. The
collector heartbeat advanced normally. Evidence is under
`.local/markets-verify-20261219/`.
