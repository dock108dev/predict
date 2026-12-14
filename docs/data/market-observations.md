# Markets and game research data

Markets reads the published Dashboard page and its exact quote revisions. Each row carries the venue ask, modeled odds after fees, selected fair odds and sportsbook, recorded EV, observed size, and age. The board timestamp describes when Predict prepared or read the page. Quote age comes from the confirmation, venue observation, or receipt clock available for that quote.

| Field | Source and basis |
| --- | --- |
| Posted odds | The admitted native quote and its stored American equivalent. |
| After fees | Effective decimal odds equal 1 plus ordinary net win profit divided by the modeled cash commitment. The screen converts that ratio to American odds. The detail retains the cash commitment and fees. The row names the modeled budget, and a fixed-profit preview names its profit target. An unverified fee or unsupported fill leaves the value unavailable. |
| Fair odds and sportsbook | The same snapshot's selected reference, projected as one sportsbook name in list reads. Earlier snapshots with missing provenance show “Reference unavailable.” A prior saved fair price uses its own reference witness. |
| Eligible sportsbook comparison | The exact saved candidate probabilities and input prices. The selected pair and alternative books show the original sides and price clocks when retained. Some older calculations retain alternative probabilities without both input prices. |
| Recorded EV | The exact published calculation or the dated last calculated value. Fee mode and calculation age remain part of the interpretation. |
| Observed size | Recorded size or an estimate derived from the supported book at the quote. Later fill availability requires current book evidence. |

The main book and exact odds receipt remain in the existing collector and market storage. `/api/research/market-export` still resolves the immutable market, pull, offer, and revision tuple.

## Retained native price history

`GET /api/research/native-market-history` uses the same tuple. The selected revision anchors a read over the exact offer's indexed snapshots, limited to the most recent 256 candidate revisions at or before the anchor. The read keeps the same market and kickoff, requires a priced observation accepted by the venue book, and deduplicates revaluations that reused the same price and observation clock. The saved receipt clock is the fallback when the venue price time is absent. The chart plots those observations as points on a common probability scale. The accompanying list links each point to its retained revision. Historical pruning can shorten this series or remove an exact observation.

## Game research

Upcoming Games uses the committed venue and sportsbook reads. Game scores uses recorded outcomes. Market history groups stored observations by game, and the legacy capture screen retains the acquisition and checkpoint evidence. The game research panel reads committed experiment decisions for the exact SportsGameOdds event and kickoff. It shows paper trades, verified passes, and unsuccessful decisions as distinct states. A source-local game or a score from a different provider requires an exact occurrence link before it can show experiment participation.

`GET /api/research/game-research` returns up to 100 decisions from discoverable campaigns. It resolves both inline and interned schedule records and filters on the original scheduled start. Ledger links target the original ticket ID. Missing decisions establish a gap in recorded evidence. A saved Watchlist entry stays in the browser and links to the exact market observation or known game identity. Both new endpoints are read-only and use zero provider requests.
