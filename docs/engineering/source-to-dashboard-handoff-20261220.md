# Predict quote delivery audit and engineering assignment

Historical assignment. For current scope and installed state, follow the
[engineering handoff](../development.md#engineering-handoff).

Paths under `.local/` and `test-results/` refer to evidence retained in the
original checkout. These records are optional and private.

## Goal

Make a received SportsGameOdds reference or Novig Production book reach its
exact open Markets and Games rows in seconds. Publish and show the current
Novig ask and size independently of an SGO refresh. Use the last committed
reference that binds the exact selection, and age its evidence independently.
Keep saved asks, size and fair odds clearly labeled after their own deadlines.
Validate display price and depth at the selected price limit regardless of EV.
Use the owner-triggered **full SGO slate** sweep to exercise delivery through
the same acquisition and publication owners.

The latest verified hosted baseline is `474ddbb191a129f0b5a64c2941c83674b70a99b5`,
schema 158, on healthy web, collector, and archive roles. Work on `main` in
the project checkout. Recheck the installed
revision and source controls at the start. The existing queue has owner work
in it. Preserve that work and add the closeout to the same queue.

## Evidence and priorities

| Stage | Evidence | Disposition |
| --- | --- | --- |
| Signed-in full SGO sweep | Sweep `8d23d53e-f937-47a0-b464-1f43d4e78053` returned and committed current reference inputs for 63 of 63 games in 25/25/13 batches. HTTP was 0.43–0.61 s per page. The last source commit took 77.46 s from queueing. | Retain the full-slate action and exact membership. Reduce receipt-to-commit latency against the 25-second funded sweep target. |
| SGO write cost and evidence | The first page spent 16.151 s executing SQL, including 7.653 s in the reference write and 5.149 s in current rows. Measured lock acquisition took 0.176 s. The raw receipts were retained. An item-audit storage-capacity gap left per-game Data Flow evidence unavailable. | Profile the expensive writes under matched SQL pressure. Recover a bounded per-game witness from durable evidence. A later advisory lock sample is separate from this transaction. |
| SGO eligibility to request | An 8:11 a.m. ET due time led to an 8:37 request. The slate had 63 games and 2,222 ordinary working objects per day. At the observed pace a full pass took about 41 minutes. | Treat scheduling coverage separately from post-receipt latency. At 63 games a full-slate 15-minute repeat requires about 6,048 returned objects a day. |
| SGO request and raw receipt | The 8:37 request returned all three games. HTTP took 264 ms and 220 reference rows committed. An additional natural sample decoded and settled three exact returned games, with roughly 7.15 seconds from receipt to SQL commit. | Split validated receipt and raw current input commit from slow dependent projections. Instrument lock, retry and publication cost before tuning. |
| SGO dependent publication | All 63 swept event generations were pending two minutes after the sweep. An earlier Virginia–Connecticut moneyline took another 7m 27s from source commit to the dependent native write clock. At 14:03 UTC, 63 of 64 generations were unfinished, with about 2.6 linked heads/s arriving against a processing budget of about one head/s. | Attribute deferred cursor turns, prove that one blocked head cannot stall other eligible work, and size the queue to drain the measured workload. |
| Novig REST | The 13:55–14:01 UTC passive sample contained 36 distinct attempt witnesses, 35 HTTP 200 receipts and 21 timely independent market commits across 42 side rows. Median HTTP was 134 ms, median selection to HTTP was 3.283 seconds, and median receipt to commit was 1.303 seconds. One attempt waited 5.5 seconds and hit a worker exception without a terminal receipt outcome. | Preserve the independent Novig writer. Trace no-starts, failed attempts, lane wait, exact receipt, commit, and expiry with bounded structured reasons. |
| Browser delivery | On the installed revision, an authored busy slate carried SGO reprice and withdrawal through to open Chromium Markets in 6.895 and 5.577 seconds. Collector commit took 78 and 88 ms. In the opening replay, Novig committed in 84 ms and painted 72 ms later using a previously accepted SGO reference. | Attribute the first visible paint in each surface. Benchmark and hosted observations have separate clocks. |
| Games authority | Signed-in Markets Verify and Games reopened Army +16.5 at the same 36¢ and identical recorded revision. The current Verify also read 20,500 contracts, sequence 4133, from Production. A separate Games query returned a Novig book 15 seconds past its deadline and took 7.196 seconds. The open browser paths do not expire every Games row from their own timestamps. | Share exact working-row identity and expiry semantics across both views. Keep exact Verify and current Verify explicit. |

Local evidence is retained under
[the December 20 audit directory](../../.local/source-to-dashboard-audit-20261220),
including the [hosted sweep closeout](../../.local/source-to-dashboard-audit-20261220/full-slate-closeout.md),
exact-build busy-slate replay, source and SQL samples, and signed-in Markets-to-Games
journey. Read the current metrics when starting a new candidate.

## Lead engineer and SME assignments

### SME 1 — SportsGameOdds admission and dependent references

Own `app/collection/native_reference_refresh.py`, the SGO ingress and source
accounting owners, and `app/storage/native_trading_sgo_publication.py`. Trace
one main reprice, one same-price confirmation, and one genuine withdrawal to
exact reference input IDs and the native dependency that used them. Include
an alternate where SGO supplies the same line. Track availability, scheduled
eligibility, selection, actual HTTP, parsed membership, quota settlement,
raw SQL commit, dependent publication queue, and reference revision commit.

Reproduce the busy source write with the full-slate inputs. Measure query plans,
row work, reads and lock lifetimes for reference, current-row and lifecycle
phases. Shorten the paid writer's critical path while preserving one settlement
and durable receipt membership across failure and retry. Recover per-game
Admin evidence under the current storage cap, including an absent market family.

Reproduce the persistent unfinished generation on disposable PostgreSQL 16.
The current maintenance code can report a completed turn while a deferred
result leaves the cursor unchanged. Record attempted generation and head,
cursor movement, current/busy/capacity/deferred reason, and any real lock
holder. Establish whether the head blocks other events. Repair that case
with exact-generation ownership and bounded progress across other eligible
events. Prioritize current linked main rows by their deadline, without copying
the scheduler's event deadline into any quote's confirmation time. Show how a
fresh Novig book can bind a newly committed SGO input ahead of wide revaluation.

Use the Admin trigger for the full currently tracked slate inside the saved
pregame scope. Select the slate once, run bounded exact-ID main-market pages
through the owner, and retain per-page receipt and per-game dispositions.
The controlled 63-game 25/25/13 replay finished in 3.48 seconds with simulated
HTTP. Repeat the installed sweep after repair when the existing budget admits
it. Measure the last source commit and the dependent row coverage separately.
Preserve the configured 15-minute eligibility cadence and existing accounting.

### SME 2 — Novig source and publication

Own the exact Novig REST collection, book validation and publication paths.
Trace accepted and deferred moneyline, spread and total markets, including a
linked main and a valid alternate. Use existing support and record a concrete
source disposition when a market lacks liquidity, schedule identity, or an
exact SGO line. Track binding selection, last book confirmation, admission,
provider HTTP, sequence, validation, queue, per-market SQL fence, committed
book and notice. Exercise a same-price confirmation, changed price, withdrawn
or empty side, schedule invalidation, and a deadline transition. Publish the
ask and size with the last committed SGO inputs that actually bind. A book
can be displayed while fair odds and EV are unavailable.

Attribute the exact failed worker attempt before changing retries. Preserve
the independent REST quote writer. Test independent Novig publication under
busy SGO intake and prove same event, market, side, line and sequence on the
board. Include a slow or failed SGO turn, a stale or absent reference, and a
protected capture. Preserve REST as authoritative. If a dedicated read-only
stream credential is available, measure stream and REST on matching book
identity and sequence without letting shadow output drive the board. The
signed-in Verify check remains a read of the displayed revision and current
Production.

### SME 3 — Markets and Games delivery

Own the quote notice and ready-revision stream, prepared versus live working
reads, browser reconciliation, and exact evidence navigation. Trace a quote
from PostgreSQL commit through notification, ready frame, request and response,
rendition, and first visible row. Timings must identify the offer and both input
revisions. Measure filtered Novig Markets, all-venue Markets, Games, and Follow
at desktop and 390 px. Attribute the 6.895-second busy-slate SGO test result.
Measure primary-key hydration, broad or delayed fallback, stream reconnection,
response body and browser merge independently.

Bring the Games browser's book and reference checks onto the current-clock
contract. Test a held packet across expiry, a delayed response, 304, lost
notification, withdrawal, and a paused source. Verify that exact links reopen
the displayed revision or offer a clearly labeled latest check when original
evidence is unavailable. Include two newly current eyes-on rows, a saved row,
and a still-priceable selection with unavailable fair odds. Compare display
price and executable liquidity independently of EV. Keep the recorded EV in
the saved view with its source label.

### Lead — shared trace, safety, and closeout

Coordinate those paths in the existing checkout and drive one guarded release
once the integrated fixtures pass. Reuse existing receipt, native publication,
dashboard delivery and T−10 diagnostics. Persist bounded operation and receipt
IDs plus the event kickoff, market, line, selection, provider receipt and
sequence, raw SQL commit, dependent commit, row revision, and visible timestamp.
Show provider HTTP, queue and lock waits separately. Record same-price, missing,
skipped, stale and timed-out cases in the denominator. Keep current SGO and
Novig facts distinct in each row. An on-demand read is separate evidence from
regular acquisition coverage.

Preserve current account, quota, storage, reservations, collection and Paper
Stops, source pauses, protected captures, grades, frozen decisions, and signed
execution guards. Keep the Paper experiment and its +3% after-fee floor scoped
to existing behavior. Use fixtures for controlled timing and execution proof.
Use read-only verification with hosted Markets and Games. Report natural
T−10 coverage if a window occurs during engineering.

## Acceptance and reporting

- Use **two seconds from a ready exact revision to the first visible row** as
  a proposed p95 engineering budget on open desktop and phone views. Show
  actual results under ordinary and busy load. An initial sample of fewer than
  20 independently committed revisions per class should report observed maxima
  and traces rather than imply a stable p95.
- For accepted Novig REST books, target **under three seconds from provider
  receipt to visible row**, within each book's existing execution deadline.
  Attribute every missed deadline. Treat pre-HTTP scheduling coverage separately.
- For SGO, first target **under five seconds from paid receipt to current exact
  visible reference** for affected working rows. Any priority owner or storage
  refusal needs an explicit reason with age. A persistent head blocking otherwise
  eligible events is a release blocker. For a comparable funded 63-game slate,
  target **25 seconds from queueing to the final source commit**. Report roster,
  ledger settlement, source commit and first visible row coverage separately.
- Include exact-ID parity across Markets, Games and Verify, both quote clocks,
  fee and depth consistency, and open-browser stale transitions. Validate
  changed and unchanged quotes, withdrawals, delayed and out-of-order frames,
  and interrupted/restarted workers.
- Run focused PostgreSQL 16 and Chromium plus the exact-build busy-slate
  `browser_tests/test_system_replay.py::test_sgo_source_to_screen` after changes.
  Confirm the installed web, collector and archive revision and schema. Then
  capture a signed-in SGO trigger and a Novig quote in Markets and Games. Log
  timing, counts, evidence paths, skip reasons, remaining limits and controls
  in the queue. Claim natural acquisition, receipt, and paint only with their
  own recorded witnesses.
