# Independent verification within the existing allowance

Two avoidable races cost the reviewer exchange capacity. On matched synthetic
slates, accounting for the actual listing order completed one more game in a
busy five-second window. Using the last sportsbook send to defer weak work
saved four Kalshi reads during a rate burst. Both changes kept paid demand
flat on these inputs. They do not imply a particular live verification rate.

## What changed

**Polymarket US.** The previous forecast found pairs anywhere in a game.
The [claim query](../app/storage/availability_jobs.py) can only take the
next pending book on that venue. In a queue of spreads alternating with totals,
that difference can consume a whole five-second attempt that cannot finish.
The [forecast](../app/collection/market_capacity.py) now walks the actual
order and uses the same half-window time check as the reader. For example,
six compatible distinct books need ten starts. The first four can share two
listings. By the fifth book, the reader has too little time to share.
Alternating families require twelve starts, even if every response is immediate.

[Scheduling](../app/storage/market_opportunities.py) keeps a game together,
excludes venues with pending or checking observations or waiting or checking
executions, and orders purchase-range groups ahead of weak ones. Games with
no prior turn precede the least recently served. Within each game the inserted
order is purchase range first, then revision ID. Kalshi work has its own queue.
Both Markets policies use the corrected forecast. A deferral consumes no
attempt, so another feasible game can proceed. An oversized comparison might
never fit, and some individual lines could have received partial checks.
Keep the full denominator visible. The forecast cannot predict new ordinary
work, expiry of a newly returned book, a throttle or a failed listing.

**SportsGameOdds.** A qualifying page used to clear the prior rate refusal,
allowing a weak game to start its exchange reads even when its sportsbook
leg would immediately refuse. The [reader](../app/collection/availability_sgo.py)
keeps the final pre-reservation rate sample, allowing for that one request
only at the attempt boundary. An empty rate window supplies no useful
rollover clock and creates no hint. The existing refusal hint still applies.
Only weak-only reviewer groups can wait on this evidence. The worker
recalculates the paced share against the current time. A new worker, account
window mismatch, clock reversal, oldest request rollover or five seconds of age
invalidates the sample. Changing demand can still cause a short unnecessary
wait or a missed prediction. The real meter, reservation, ordinary discovery,
working pulls, checkpoints, unresolved charges, source controls and execution
checks remain authoritative. No ledger query or paid lane was added.

## Matched evidence

Run `.venv/bin/python -m scripts.replay_paper_capacity` offline. The final
four records come from [matched](../scripts/replay_paper_capacity.py). For
the baseline we ran the same fixtures with `group_blocker` and
`availability_sgo` from `7bcf77e`, omitting the new optional `on_dispatch`
output argument. Both use disposable SQLite ledgers and actual Markets
rate admission before and after the modeled usage check. Provider reads,
worker timing, queue arrivals and exchange responses are authored. No
production traffic, purchases or account observations are included.

The arrows compare baseline to current. Each event page is one distinct
request, one modeled meter check and one charged object here, including
the empty result. The JSON separates `objects` charged from
`returned_events`, which stays unknown for an interrupted reservation.
The paired column counts revisions with both outbound
starts. A complete game needs a conclusive result for every member.
The last column shows p95 pre-admission wait among admitted members and
p95 admission-to-both-starts among paired members. A short wait can coexist
with missed work.

| Input | Paired / eligible | Purchase range | Conclusive | Complete games | Pages | Exchange GETs (KiB) | p95 wait / dispatch ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| Normal PMUS | 4/4 | 4/4 | 4 | 2/2 | 2 | 6 (96) | 1,200 / 801 |
| Busy PMUS | 5/12 → 6/12 | 5/12 → 6/12 | 5 → 6 | 0/2 → 1/2 | 1 | 10 (160) | 0 / 4,001 |
| Kalshi under rate pressure | 2/4 | 2/2 | 2 | 2/4 | 2 | 8 (128) → 4 (64) | 1,200 → 0 / 125 |
| Same, last page empty | 2/4 | 2/2 | 1 | 1/4 | 2 | 8 (128) → 4 (64) | 1,200 → 0 / 125 |

All terms expire at 5,000 ms. Scheduling opportunities are 200 ms apart.
Each GET takes 125 ms and each exchange response is 16 KiB. PMUS starts
are at least 500 ms apart. The first exchange dispatch takes at least
1 ms. The synthetic rate is 50 requests per minute with one protected.
Each qualifying revision has +6% EV. A timely complete response yields
an economic skip to isolate verification from execution.

- Normal games each have two adjacent totals. Two paired checks per object
  survive, and both games finish.
- In the busy case, the first game alternates six spreads and totals.
  Previously its first five checks completed and the second game missed
  the window. Now the first game waits and all six compatible totals in
  the second game finish. Paired coverage goes from 41.7% to 50%, or
  five to six checks per object. Six members remain unserved.
- Ten prior local rate slots are occupied in each Kalshi case. One
  qualifying game and two +1% games arrive together. Another qualifying
  game arrives 600 ms later. It waits 200 ms in the baseline and starts
  immediately with the hint. Both weak games remain unpaired throughout,
  saving two exchange calls each. Each paid object supports one paired
  check. An empty page leaves the later game inconclusive.
- The oldest unpaired revision reaches 5,000 ms in each adverse case.
  Each JSON game records arrivals, EV, member counts, first deferrals
  when applicable, admissions, paired checks, GETs and outcomes.

The [broader cost curve](paper-capacity.md#coverage-versus-cost) covers
ordinary collection, Markets, local review, hypothetical supplementary
work, absent meters, cooldowns and interrupted reservations. At identical
cost, expanding local review from four to sixteen captured lines preserves
four independent checks. The other twelve stay local. Supplementary dispatch
remains off. No ceiling or allowance changed.

## Regression and rollback

[Reader tests](../tests/test_availability_sgo.py) exercise the actual
guarded collector with mock transport, including competing rate usage
during metering and Stop after reservation. [Capacity tests](../tests/test_market_capacity.py)
cover queue order, exact listing identity, late peers, ordinary priority,
holds and replay totals. The disposable PostgreSQL tests for
[contention and restart](../integration_tests/test_main_contention.py),
[busy venues](../integration_tests/test_market_opportunities.py) and
[weak deferral](../integration_tests/test_main_measurements.py) supplement
the authored timing model. These checks establish behavior under those
fixtures only.

No migration, configuration change or new process is needed for these
two forecasts. A code rollback using the normal guarded release procedure
restores the prior estimates. Restart drops the hint. Preserve durable
attempts, holds and unresolved charges across any restart.
