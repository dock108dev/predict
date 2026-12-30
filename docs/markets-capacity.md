# Capacity for Markets-driven experiments

See [Paper Trading capacity and storage](paper-capacity.md) for the ongoing reviewer, out-of-window replay, integrated timing and 1,000-purchase sensitivity.

The `markets-1` run records a positive interval before allocating any
verification work. A refusal leaves the opportunity visible. Preserve
[collection controls](sportsgameodds-operations.md), the
[storage budget](main-storage.md), the purchase cutoff and the five-second
verification window. Legacy runs retain their original scheduling rules.

## Which work runs first

The scheduler keeps the complete current comparison together across venues.
One busy venue can hold its own game without stopping another game that
needs only the other venue. Purchase-range work has priority. Within each
class, unserved games precede the oldest last turn. Both exchange readers
check for a ready execution after a verification group.

Before admission, the [forecast](../app/collection/market_capacity.py)
counts two calls per Kalshi member and a book per Polymarket US member.
Only adjacent claims in that venue's queue can share a listing. The game
arrives in purchase-range order, then revision ID order. Distinct slugs
must match on event, league, family and start. The forecast allows a shared
listing only if at least half the result window remains after the first book.
The reader claims the adjacent peer before either GET, so a late peer gets
its own listing and cannot pair with the next claim. Even with ideal
pairing, seven books need eleven starts and cannot fit.
The forecast uses the current wait and
median of up to sixteen successful HTTP response times from the last
verification window. Without observations it checks the physical minimum.
A stale estimate cannot authorize a request.

A comparison can consume its only attempt on unchanged terms even when
one reader never sends. The admission snapshot now defers the whole game
if a required exchange already has queued ordinary work, no transport slot,
no budget information or a cooldown that the reader cannot wait out.
The next maintenance turn rechecks the current revision and capacity.
A deferral reserves nothing and starts no five-second clock. Another game
using only a free venue can proceed. The estimate can age while SQL runs,
so a new arrival can still prevent a send. A sustained queue can outlast
the offer. Previously attempted terms retain the existing retry rules.

At dispatch, queued Markets work takes priority over either experiment
reader. Waiting for study pacing or checking controls leaves the transport
permits and Polymarket US start lock free. Each study book must leave room
for a listing. After at least two ordinary starts the reader projects the
ordinary request rate and average decoded bytes through the end of the
hour. It protects the greater of this projection and the existing
time-proportional reserve, plus outstanding reservations. A burst can
change that estimate between reads. Clock, Stop, pause, throttle, budget
and identity checks still apply to the listing and to independent execution.

The [SportsGameOdds reader](../app/collection/availability_sgo.py) shares
only a fresh exact-event page across members committed before dispatch.
A post-reservation control check can still cancel an unsent request. The
reader retains the account and operating ceilings, checkpoint reserve,
one ordinary request and at least one ordinary page. It uses accrued
working credits after billed and unresolved exposure, protecting discovery
and the next 15 minutes of projected scheduled objects. It also leaves
room for working turns and discovery pages due in the next minute. Due work,
unavailable meter evidence and source holds take precedence.

For weak-only groups, the reader paces requests from the oldest start in
the rolling minute. It allows an initial burst of one verification
window's share, then accrues the remaining unprotected rate proportionally.
A purchase-range group can draw the remaining slots immediately. Both
use the same ledger and protected reservations. A refused weak request
records `sgo_purchase_headroom`. The ongoing reviewer can also defer weak
work before enrollment from the [most recent rate observation](paper-verification.md).
A later material change can receive its own decision. This choice reduces
weak coverage when demand peaks.

## Reproduce the synthetic comparisons

Run from the project root with no provider access or database.

```sh
.venv/bin/python -m scripts.replay_market_capacity
.venv/bin/python -m pytest -q tests/test_market_capacity.py
```

The [replay](../scripts/replay_market_capacity.py) compares fixed internal
controls, removal of those controls in simulation, and adaptive scheduling.
All three receive the same synthetic positive revisions. The fixed control
applies four groups, a ten-second cooldown and eight study objects per
15 minutes to this input. The unrestricted simulation removes those
internal gates only. It cannot change any installed setting.

### Five changes in one minute

Each game has one continuous positive offer. Its EV changes from +0.5%
through +1%, +1.5%, +2% and +6% at 12-second intervals. The last change
is in purchase range. Games alternate between Kalshi and Polymarket US.
Assume two hundred milliseconds per GET, one serial sportsbook reader
including an account check and one paid page, a free scheduler turn
every two hundred milliseconds, 50 event requests per minute with one
protected, sufficient daily and storage room, and no other due work.
Assume timely complete checks return an economic skip. A later revision
supersedes unfinished work. The simulation starts with every positive
already known and selects no order, so independent discovery completeness
and execution success are unavailable.

Each triplet gives the fixed, unrestricted and adaptive counts in that
order. Coverage counts distinct games with both legs sent at least once.
Purchase-range coverage requires both starts for the +6% revision itself.
The denominator for each coverage column is the number of games.
Conclusiveness counts timely complete checks over checks with both sends.

| Games | Covered | Purchase range | Adaptive conclusive | Adaptive worst wait to admission |
|---:|---:|---:|---:|---:|
| 1 | 1 / 1 / 1 | 0 / 1 / 1 | 5 of 5 | 0 s |
| 4 | 4 / 4 / 4 | 0 / 4 / 4 | 20 of 20 | 1 s |
| 10 | 8 / 10 / 10 | 0 / 9 / 10 | 47 of 47 | 3.8 s |
| 20 | 8 / 20 / 19 | 0 / 0 / 8 | 49 of 49 | 8.8 s |
| 27 | 8 / 27 / 25 | 0 / 0 / 6 | 46 of 49 | 11.8 s |
| 30 | 8 / 30 / 26 | 0 / 0 / 6 | 46 of 49 | 11.8 s |
| 50 | 8 / 49 / 37 | 0 / 0 / 6 | 47 of 49 | 11.8 s |

At 50 games the adaptive policy traded 12 games of overall coverage for
six additional purchase-range checks. The p95 delay from admission to
both starts was 400 ms there. The worst pre-admission wait was 11.8 s.
The JSON includes unsent, superseded, late and rate-limited counts. A
short dispatch time alone cannot establish adequate coverage.

### Separate exchange pressure test

The [hourly replay](../scripts/replay_kalshi_hour.py) submits 9,800
uniform ordinary Kalshi starts of 16 KiB each. One verification per
game per minute uses two serial 200 ms GETs of 8 KiB each, with no
execution or sportsbook leg. The fixed control submits only the first
four groups per game. The unrestricted control and adaptive case submit
all 60 per game to isolate exchange admission. The ordinary-only run
finishes with 0.367 s between the last ordinary start and hour end.

| Games | Unrestricted ordinary starts displaced | Adaptive displaced | Adaptive checks completed |
|---:|---:|---:|---:|
| 1 | 0 | 0 | 60 |
| 4 | 248 | 0 | 99 |
| 10 | 729 | 0 | 98 |
| 20 | 889 | 0 | 92 |
| 27 | 889 | 0 | 92 |
| 30 | 889 | 0 | 92 |
| 50 | 889 | 0 | 92 |

At four games the unrestricted run completed 224 checks and left a
91.469 s ordinary tail. Adaptive scheduling refused 141 checks while
preserving the ordinary-only tail. These results isolate uniform
demand and modeled response sizes. Verify actual burst shape, receipt
to commit latency, queue age, provider charges and cold-start behavior
during a separately authorized observation before relying on those rates.
