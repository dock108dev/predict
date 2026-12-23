# Why an exchange price can lack an exact comparison

On December 23, 2026, two separate conditions kept bets off Ranked EV.
Some provider team names lacked a reviewed identity. Also, a trading
venue's main line could fall outside every sportsbook's main line. The
ordinary refresh requested only main lines more than two hours before
kickoff. It never asked for those other prices in that window.

## Historical baseline

The 11:16 UTC snapshot on `841d60a7` counted active offers in the next
24 hours, priced from −500 through +500 inclusive, with at least $25
available to buy at the best level. This precedes final ranking and
grouping. Each side and exchange counts separately.

| Venue | Market | Offers | No exact pair | One book | Game unresolved | EV |
|---|---|---:|---:|---:|---:|---:|
| Kalshi | Moneyline | 79 | 0 | 0 | 7 | 72 |
| Kalshi | Spread | 671 | 595 | 8 | 33 | 35 |
| Kalshi | Total | 615 | 532 | 7 | 54 | 22 |
| Polymarket US | Moneyline | 39 | 0 | 0 | 0 | 39 |
| Polymarket US | Spread | 657 | 582 | 10 | 26 | 39 |
| Polymarket US | Total | 669 | 567 | 14 | 50 | 38 |
| **Both** | **All** | **2,730** | **2,276** | **39** | **170** | **245** |

The 2,276 include 943 alternates, 1,322 unknown roles and 11 Polymarket
US mains (two spreads and nine totals). The grouped export had no offer
IDs. The first retention check found just 16 surviving native snapshots
from before the cutoff, all alternate or unknown. The 11 original mains
remain unattributable.

## Independent cross-check

At 16:01 UTC the same filter returned 2,911 offers. The 21 matched games
had 504 available trusted prices, all main lines. Matching pairs separately
by game, family, exact strike and book, reversing the away handicap sign,
found zero complete pairs for all 2,409 offers marked missing. Exactly 37
offers had one book and 253 had two or more. The other 212 failed game
identity. There was no evidence of lost eligible pairs among matched games.

One exact-event request included both sides, all four trusted books and
no alternates. Its accepted membership and current prices agreed on the
receipt. Both exchanges listed 227.5 on that game, Polymarket US as main
and Kalshi as unknown. All four books supplied 228.5. Polymarket US also
listed 213.5 as an alternate. Each exclusion was correct. All 23 missing
main offers in this later sample had zero complete pairs. The retained
quote revisions and history for the upcoming slate contained no alternate
prices. How many the provider would have returned remains unknown.

## Replay and change

A separate 16:04 UTC read froze 212 identity exclusions, the nine relevant
college game records and both games' 48 trusted prices. Replaying the same
inputs through game linking, reference selection and native fee calculation
recovered 10 EVs from zero, all negative. Only the reviewed season, exact
team label and SGO team ID for [Idaho](https://govandals.com/sports/mens-basketball)
and [Dayton](https://daytonflyers.com/sports/mens-basketball) were added.
The other ordered team and scheduled start still have to match.
Two totals had both venues present. Their exceptional settlement terms
were not proven equivalent, so the existing grouping rule preserved 10
distinct venue bets for eight selections. The fixture below separately
checks grouping when the rules are established as equivalent.

| Venue | Market | Recovered | No pair | One book | Reversed roles |
|---|---|---:|---:|---:|---:|
| Kalshi | Moneyline | 0 | 0 | 0 | 8 |
| Kalshi | Spread | 0 | 16 | 2 | 21 |
| Kalshi | Total | 2 | 29 | 0 | 31 |
| Polymarket US | Spread | 4 | 40 | 0 | 0 |
| Polymarket US | Total | 4 | 55 | 0 | 0 |

The [working scheduler](../sportsgameodds-operations.md#discovery-and-refresh)
can now use one paced slot to request a single game's alternate lines.
It keeps the oldest due game first and retains main-line batches under
pressure. Discovery, manual refresh and paper acquisition stay separate.
There is no immediate fallback request or budget increase.

For 374 returned game appearances in 125 historical refreshes, splitting
the same successful batches entirely would require 374 refresh requests
at the same 374 returned-object charge. Empty, failed or delayed responses
can change both counts. The 15-second minimum after each completion allows
at most 60 such single-game starts per 15 minutes, versus 180 game slots
in three-game batches before other guards. Actual throughput may be lower,
including zero on Stop. An overrun causes the next distant turn to batch.
After release check working delays, discovery progress, reference admission
time, paper reader contention and exact delivered coverage under normal load.

## Reproduce offline

- Run `.venv/bin/python -m pytest tests/test_activity_mode.py tests/test_native_trading.py`
  for pacing, signed lines, exact roles, wrong time, neighboring totals,
  missing opposing prices and a change in the conservative reference.
- Run the following PostgreSQL 16 test for admission through Ranked EV.
  A Polymarket US main and Kalshi alternate start without an exact reference.
  One complete pair keeps both out. The second complete pair recovers
  both into one compatible group with the saved after-fee values.

```sh
.venv/bin/python scripts/ci/postgres.py --report-dir "$(mktemp -d)" \
  --tests tests/test_sgo_delivery_sql.py::SgoDeliverySQL::test_distant_sportsbook_alternate_reaches_both_exchanges_once_after_complete_pairs
```

Only the controlled test supplies the missing alternate response. No
recovery count here is a live production gain or a paper fill.
