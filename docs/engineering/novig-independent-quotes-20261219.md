# Independent Novig quote publication

The code keeps Production REST as the Novig quote authority. Due pregame
main markets have their own bounded publication queue and exact-market
transaction. SportsGameOdds collection policy, request cadence, account
windows, quota reservations, paid receipts, and archive admission are unchanged.
This is an implementation and local verification report; no hosted installation
or live timing improvement was verified in this session.

## Publication and authority

`NativeTrading.read_novig` routes due main-market pairs to a separate bounded
queue. This queue and the publication worker do not wait for the ordinary
catalog writer or the paid sportsbook admission event. The normal HTTP request
spacing, collection cutoff, original book deadline, owner Stop, source pauses,
and runtime identity checks remain in force.

The exact writer takes the independent lane advisory lock `901130`, then the
exact `(event,market)` lock in namespace `901129`, and the existing shared
runtime authority fence. Every ordinary Novig publication participates in the
same market lock. The writer atomically inserts immutable quote revisions,
updates working heads and sends their notifications. It reads the sportsbook
revision already committed in its repeatable-read snapshot. It performs no
catalog acquisition, settled ingestion, bulk native revaluation, or retention
cleanup inside that commit.

The original deadline bounds lock/statement waits and is checked again after
projection. A book expiring during projection raises a transaction exception,
rolling back the revision and working head. The recorded disposition is
`native_book_confirmation_expired`; rejection evidence retains market,
outcome, source revision, sequence, request/receipt time, and original deadline.
The two reciprocal outcomes share one receipt item with two exact destinations.
Diagnostic receipt retention remains subject to the existing bounded audit
storage policy; an audit capacity gap is explicit in that policy.

Ordinary publication is capped at 24 selections. The independent lane is
serialized across connections and conservatively reserves one full ordinary
batch when checking the snapshot and physical board allocations. This keeps
concurrent independent publication within the existing storage budget without
running snapshot eviction on the quote transaction.

## Paid sportsbook admission and deferred work

`queue_page` writes an event reference-delivery revision in the same paid
SportsGameOdds transaction as its source receipt and accounting. Native
snapshot construction runs afterward in maintenance transactions of at most
two heads. An optional maintenance capacity or disk failure rolls back that
batch without rolling back the already committed paid receipt. The event
advisory lock namespace is `901131`; the final decision/send fence must share
that event key when checking current exact inputs.

The current-read, observed/Paper-read, exact-detail and coverage queries compare
the snapshot's reference-delivery revision against the durable event revision.
A mismatch revokes current EV and Win $25 authority, including when a newly
arriving sportsbook did not appear among the old snapshot's inputs. It does
not discard the observed Novig price. Exact source input identities and
revisions are retained in `sgo_delivery.inputs`, including reciprocal
withdrawn inputs even when no valid reference probability remains.

Draining marks the event revision completed but retains it. This prevents
paused or skipped old heads from regaining current EV when the queue finishes.
A new exact quote joins the committed references and carries the current event
revision. Ordinary maintenance can prune completed witnesses only after their
retention horizon and after no native head references the event. The witness
table is counted in the board's storage allocation. Identity maintenance also
uses a cursor and the 24-selection ordinary publication bound.

The existing strict above-3% after-fee floor, $25 net-win basis, decision
window, adverse allowance, frozen economics and Paper guards are untouched by
this quote implementation. Dispatcher and final-send fence changes are owned
by the separate recovery assignment.

## Before and after evidence

The retained Arkansas–Arizona sequence `1652` had these original stages:

| Stage | Retained incident |
| --- | ---: |
| HTTP | 346 ms |
| Novig ordered queue | 1,123 ms |
| Local publication queue | 67,787 ms |
| Paid sportsbook admission wait | 26,860 ms |
| PostgreSQL publication advisory lock | 1.911 ms |

Receipt was `2026-12-19T23:21:14.936636Z`; the original book deadline was
`23:21:19Z`. Commit returned at `23:22:51.369667Z`, approximately 92.370 seconds
past that deadline. These are the original retained clocks, not refreshed
replay clocks.

The portable overlap fixture holds an ordinary writer open while the paid
admission event is unset. The independent due quote completes before either
block is released. Its measured scheduling values are retained in
`.local/novig-independent-20261219/novig-independent-portable-timing.json`.
This fixture uses a mock writer, with no HTTP, PostgreSQL, browser paint or
Win $25 decision. Its sub-millisecond queue/batch durations prove the local
scheduling bypass only. They are not an after-fix replacement for the original
346 ms HTTP or the hosted receipt-to-commit/paint trace.
The final fixture measured 0.007 ms local queue wait, 0 ms paid-admission wait,
and 0.235 ms batch duration; these are mock-writer scheduling measurements.

## Verification and remaining qualification

The portable tests cover independent scheduling during both competing blocks,
original-deadline rollback without a diagnostic timing object, reciprocal
rejection grouping, exact withdrawn input revisions, all four reference-read
paths, and fresh-price/no-current-reference execution refusal. The existing
native trading and quote-authority portable suites are included.

The PostgreSQL tests were authored for simultaneous unrelated publication and
paid-admission fencing, visibility of the atomic quote/head commit, exact
expired rejection with unchanged decision/order counts, and durable invalidation
after paused-head queue completion. The existing SGO delivery suite retains
source-status, withdrawal, exact identity/clock, capacity rollback, receipt
input, and unrelated-offer regressions, with revaluation now explicitly outside
the paid commit and large fanout spread over bounded transactions.

Run the focused checks from the checkout:

```sh
.venv/bin/python -m pytest -q \
  tests/test_novig_independent_publication.py \
  tests/test_native_trading.py tests/test_native_trading_quote.py

.venv/bin/python scripts/ci/postgres.py \
  --pg-config /opt/homebrew/opt/postgresql@16/bin/pg_config \
  --report-dir test-results/novig-independent-pg16 \
  --tests tests/test_novig_independent_publication_sql.py \
  tests/test_sgo_delivery_sql.py tests/test_native_trading_sql.py
```

The PostgreSQL 16.15 attempt stopped during disposable `initdb`: macOS denied
`shmget` with `Operation not permitted`. No SQL test executed. The exact log is
`.local/novig-independent-20261219/postgres-attempt.log`; portable results and
skip counts are in `portable-closeout.log` beside it. Python compilation,
Ruff and `git diff --check` were run locally.
The focused combined run passed 100 tests and skipped 39 PostgreSQL-dependent
tests in 10.42 seconds. Skips do not qualify the PostgreSQL behaviors.

Migration 157 is required for this quote change. The independent dispatcher
recovery release remains a separate artifact. Installed role health, live
signed-in Markets/Games/Verify, natural-wave counts, full paid accounting
replay, browser paint timing, and the live source-to-decision trace remain
unverified here because the guarded release/hosted and disposable SQL access
were unavailable. The code does not alter the SportsGameOdds scheduling
configuration; an effective hosted 15-minute schedule witness still requires
the installed collector read.
