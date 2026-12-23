# Ranked EV refresh under price bursts

A new price can reach storage while an older page is still building. The
December 23 watch on `841d60a7` measured a median 8.10 seconds per wide build
and 13.51 seconds between distinct prepared pages. Recomputing 1,313 page
samples gave median head execution 4.42 seconds, decoding 1.36 seconds,
valuation 66 ms and grouping 4.9 ms. The median combined execution and decoding
share was 72.88%. These are server measurements. The focused reader used by
a server without prepared views has a different path to the browser.

## What changed

The [wide publisher](../../app/dashboard/research_api.py) still reads every
offer in one repeatable-read transaction. The
[reader](../../app/storage/native_trading_dashboard.py) now evaluates the
event phase once per game in each batch. For example, if 100 alternate
spreads on one game still lack a reference, each needs its current price
and availability, but they all share a game status.

For unchanged, priced Kalshi and Polymarket US offers without a reference,
saved links or a committed valuation, the publisher can reuse the immutable
snapshot fields and original display JSON. SQL must still find that exact
revision, check the current book, game, time and pending updates. An arriving
reference or a changed revision takes the full path. Each view decodes fresh
display objects. The [projection](../../app/storage/native_trading_projection.py)
copies the fields whose keys it edits, preserving the saved version.
Reuse is limited to the last wide read, 8,192 entries and 32 MiB of view
strings. The limit affects reuse only. Action, paper, narrow Novig and
focused reads continue to use their own evidence.

The [publisher](../../app/dashboard/dashboard_worktable.py) previously notified
a tab when a Novig overlay was ready. A completed wide page could still wait
for the next five-second browser poll. Now the [update stream](../../app/dashboard/dashboard_updates.py)
also carries the version and publication time of the completed wide page.
This happens only after the HTTP reader can serve it. An interrupted build
preserves its previous page and emits no new version. A queued price notice
or a Novig update can travel in the same message.

The [browser](../../app/dashboard/opportunity_static/current/dashboard.js)
checks its current minimum purchase amount and the wide version, including
when a later Novig quote is layered over that version. An eligible hint
requests the usual page through the ordinary HTTP freshness checks. A read
already in progress gets one follow-up. Polling still covers reconnects,
lost messages and older servers. The event carries no price and establishes
no evidence of a particular offer appearing on screen.

## Controlled comparison

Run the [PostgreSQL benchmark](../../scripts/dashboard_refresh_benchmark.py)
in the ordinary checkout with PostgreSQL 16.

```sh
.venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" --tests scripts/dashboard_refresh_benchmark.py
```

The fixture repeats spread images for volume, paired groups and ties. Each
slate has 5,300 offers, with 2,730 meeting the displayed price and size
filters. The initial modeled population is 129 Kalshi and 116 Polymarket US.
The second slate adds 400 modeled offers per venue. That is a sensitivity
test for [#83](https://github.com/dock108dev/predict/issues/83). It does
not estimate how many comparisons are recoverable. The single game and
shared reference inputs simplify the event and witness mix.

Each turn publishes 24 price changes through the normal writer. The two
readers alternate first access to the same committed state. The comparison
requires identical packets, every group and quote, exact EV, order, saved
evidence, schedules and filtered results. The
[regression test](../../tests/test_native_trading_sql.py) also exercises
reference arrival, expiry, source closure, active state, pending updates,
mutable views, changed price, a different stake and a full cache.

Each cell below is median / nearest-rank p95 in milliseconds over 20 paired
bursts per slate on local PostgreSQL 16.15 and Python 3.14.5. The first
pair with plan collection is excluded. Stage timings overlap the total.
CPU covers the Python reader. Execution includes transfer to its cursor.

| Stage | 245 before | 245 after | 1,045 before | 1,045 after |
| --- | ---: | ---: | ---: | ---: |
| Wide build | 1,157 / 1,289 | 812 / 914 | 1,263 / 1,362 | 927 / 1,094 |
| Head execution | 482 / 541 | 268 / 282 | 530 / 559 | 325 / 353 |
| Head decoding | 232 / 348 | 222 / 338 | 265 / 335 | 251 / 422 |
| Valuation | 20 / 21 | 21 / 22 | 22 / 23 | 23 / 27 |
| Display projection | 209 / 412 | 103 / 221 | 230 / 413 | 113 / 332 |
| Reader CPU | 700 / 801 | 554 / 650 | 749 / 860 | 606 / 756 |
| First-page selection and JSON after build | 39 / 133 | 39 / 43 | 40 / 44 | 39 / 52 |

All 40 paired builds were faster. At higher coverage the decoding tail
increased even as overall p95 fell. First-page JSON sizes agreed. Cached
view strings used 20.0 and 16.8 MiB respectively, plus dictionary and scalar
overhead. The harness kept both results for equality checks. Its shared
high-water resident size reached 511 and 532 MiB, so it cannot isolate a
per-service memory change.

One EXPLAIN ANALYZE pass over the same 5,300 rows before and after warming
the cache measured 323 to 179 ms at baseline coverage and 370 to 218 ms at
higher coverage. Shared buffer hits fell from 193,679 to 164,657 and from
196,612 to 183,057, with zero physical reads reported by those plans.

## Publication and collection

With the real five-second scheduling delay, explicit change notices and
atomic saved-page publication, the two measured intervals at 245 comparisons
were 6.45 and 6.43 seconds before, 5.87 and 5.89 seconds after. With 1,045,
they were 6.32 and 6.56 seconds before, 6.14 and 6.07 seconds after.
The fixture aligns the game clock and leaves scheduler time unchanged.

Across the 20 bursts before paired reads, median simulated receipt to commit
was 58.9 ms at 245 comparisons and 60.1 ms at 1,045. Submission to commit
took 56.0 and 57.2 ms. The receipt clock starts at fixture construction.

A concurrent writer in the same interpreter slowed from 64.9 to 72.8 ms
and 75.0 to 82.3 ms median receipt to commit, four samples per arm. To check
for a database delay independently of Python thread scheduling, a separate
collector process published eight bursts per arm while reads ran. Medians
were 71.8 to 69.4 ms and 71.2 to 70.0 ms. All 24 revised offers in each
burst appeared on the following read. This small replay cannot establish
production contention, provider latency, browser paint or a hosted percentile.
Verify the installed revision and compare exact signed-in rows with storage
after an authorized release.

## From a committed change to a visible price

Use the [Chromium benchmark](../../scripts/ranked_refresh_benchmark.py) with
the same PostgreSQL runner. For example, run this from the checkout.

```sh
RANKED_BASELINE=0 RANKED_MODELED=1045 RANKED_WIDTH=390 RANKED_PAPER=1 PYTEST_ADDOPTS=-s \
  .venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" --tests scripts/ranked_refresh_benchmark.py
```

The baseline switch (1) disables snapshot reuse and the wide notification
in the same build. Both arms retain per-game phase lookup. Set width to
1360 with paper off (0) or 390 with disposable paper enabled (1).
The fixture sends three bursts at 6.5, 18 and 29.5 seconds after initial
publication. All launches landed within 11 ms of their targets. It matches
one changed Kalshi leader from each burst against the committed SQL snapshot,
the actual prepared page and a visible DOM revision after two animation frames.

| EV offers | Width | Commit to visible median | Receipt to visible median |
| --- | --- | ---: | ---: |
| 245 | 1360 | 5.36 → 1.34 s | 5.46 → 1.41 s |
| 245 | 390 | 5.38 → 1.33 s | 5.45 → 1.44 s |
| 1,045 | 1360 | 6.39 → 1.34 s | 6.48 → 1.43 s |
| 1,045 | 390 | 6.88 → 1.35 s | 6.96 → 1.45 s |

Across six updates per arm per slate, median time from publication to
visible fell from 1.83 to 0.41 seconds and from 3.81 to 0.42 seconds.
The slowest commit to visible fell from 7.90 to 5.37 and 7.92 to 5.90 seconds.
With six measurements nearest-rank p95 is the maximum. Browser automation
samples visibility and adds its own delay. These are controlled timings
on a synthetic slate, with neither a real feed nor a hosted network.

Scheduling still matters. In a separate desktop trial at 245 comparisons
each paint triggered the next burst immediately. Earlier notification then
left a longer wait for the next scheduled build. Median commit to visible
rose from 4.87 to 5.87 seconds even as publication to visible fell from
1.76 to 0.12 seconds. That trial answers a different question. Keep the
arrival schedule independent of display time when comparing versions.
