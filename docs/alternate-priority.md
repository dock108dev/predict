# Should a negative NBA main change the order of alternate checks?

Keep the full in-scope evaluation. In this stress test, a spread that looked
unpromising through eleven points and at the outside strike could have a
qualifying price fourteen points away. The proposed order delayed the
first qualifying screen on the held-out sample. Dropping the remaining
checks would also change which side the screen picked on three of seven
decision frames. This is a counterexample to safe pruning. Its frequency
in real markets is unknown.

## What the replay measures

The [offline replay](../scripts/alternate_priority.py) compares the ordinary
offer-ID order with a two-pass order on the same immutable rows. Only the
stress test simulates omitting pass two. No application setting invokes
this replay.

- Preserve the inclusive ±500 boundary using exact posted probabilities.
  Apply it only to known alternate spreads and totals.
- Group by game, league, venue, period, family, selection and reference
  book. A missing, stale, inconsistent, sparse or one-sided ladder keeps
  complete evaluation. A withdrawal or re-entry is a new frame.
- For a reliable NBA main at or below the trigger, inspect the same
  selection in both directions within the band, the next available
  strike on each side and both ends. An improvement of two percentage
  points relative to the previous probe or main, EV of at least −2%, or an
  uncertain result reopens the full ladder. Each choice sees only the
  values already calculated.
- Use the [same $10 risk model](../app/comparison/main_risk.py), exact
  venue fees, legal quantity and effective odds rules in both orders.
  Count positive fully supported after-fee returns separately from
  qualifying screens. A selection is a provisional application of
  [main-first ranking](../app/comparison/main_first.py) to screened terms.
  Independent verification and subsequent execution remain unmeasured.

The [frozen input generator](../tests/alternate_priority_fixture.py) creates
three development games and five held-out games, split by game before
scoring. Each has a spread and total, 45 strikes per family before a
deliberate hole. Eleven decision frames contain 989 side observations.
They include changing asks and anchors, both fee models, a missing
reference, expiry, withdrawal, re-entry and deliberately hidden positive
prices. The calculator matched an independent integer cash-flow check on
986 priced observations. A separate check on seven retained Memphis and
Philadelphia NBA decisions matched their exact fee, maximum legal size
and EV. Those selected historical decisions have no complete simultaneous
ladder for this comparison. They are excluded from the table.

## Held-out sensitivity

Each row uses the same seven frames across five games, with 629 side
observations, 28 positive values and 14 qualifying screens. The full
two-pass order matched the complete baseline for every priced side.
The following losses apply only to simulated exclusion of deferred sides.

| Main trigger | Spread / total band | Deferred | Missed positive | Missed qualifying | Changed selections | Worst game missed qualifying |
|---|---|---:|---:|---:|---:|---:|
| −5% | 5 / 6 | 230 | 16 | 8 | 4 | 2 |
| −5% | 10 / 15 | 90 | 12 | 6 | 3 | 2 |
| −7.5% | 5 / 6 | 202 | 14 | 7 | 4 | 2 |
| −7.5% | 10 / 15 | 90 | 12 | 6 | 3 | 2 |
| −10% | 5 / 6 | 144 | 10 | 5 | 3 | 2 |
| −10% | 10 / 15 | 70 | 10 | 5 | 3 | 2 |
| All three triggers | 15 / 20 | 0 | 0 | 0 | 0 | 0 |

At −10% and 10 / 15 points, the development split had zero missed
qualifiers. On the held-out split it missed two of seven qualified spreads
and three of seven qualified totals. Separately selecting each family's
band on development games by fewest missed qualifiers, then fewest missed
positives, then most deferred checks picked −10% / 5 points for spreads.
It still lost two qualifying spreads on held-out games. The best total
setting by this rule deferred nothing. The retained Philadelphia example
also changes sharply, from −7.25% at −11.5 to −7.51% at −16.5 and −0.95%
at −18.5. The [regression](../tests/test_alternate_priority.py) checks
what each probe can actually observe.

### Cost and scope

Local process CPU, median of three passes at −10% and 10 / 15 points,
summed across the held-out decisions. The baseline consumed 152.87 ms,
complete priority 155.61 ms, and the simulated exclusion pass 138.58 ms.
Time to first qualifying screen summed to 58.49 ms in the baseline and
74.61 ms with priority. These subsecond measurements are noisy, and CPU
time to screen excludes all publication and queue wait.

| Resource | Effect in this offline comparison |
|---|---|
| SportsGameOdds requests and billable objects | Zero requests and zero objects. Local ordering saves no upstream cost. |
| Exchange REST requests and WebSocket processing | Zero requests and zero frames. Identical retained inputs for both orders. |
| SQL calls and database writes | Zero calls and zero writes. |
| Storage | Same 1,169,500-byte fixture. Zero production storage savings. |
| Publication latency | Unmeasured. The replay has no publisher. |
| First-pass comparison set | 70 deferred sides in the starting policy. Full evaluation restores every comparison. |

## Reproduce

From the checkout with test dependencies installed, run the following in
a disposable directory for output.

```sh
work=$(mktemp -d)
python -m tests.alternate_priority_fixture > "$work/frames.json"
python -m scripts.alternate_priority "$work/frames.json" --bands 5,6 10,15 15,20
python -m pytest -q tests/test_alternate_priority.py
```

The frozen input SHA-256 was
`5188c50eebce58286f54904777cb7fd97149b506a1433f62f3bf2e22fbb59010`.
The CLI accepts triggers as ratios, such as `--triggers -0.05 -0.075 -0.10`,
and an integer `--odds` limit. Each input frame includes a game, split,
decision instant and sides. Each side needs the raw book, selection
identity, anchor and role, fresh reference probability and reference
clocks. Supply these only from a prevalidated point-in-time cohort.
Do not combine observations across games or use later prices to fill gaps.
