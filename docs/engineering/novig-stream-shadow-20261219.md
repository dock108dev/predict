# Novig signed pregame stream shadow — December 19, 2026

REST remains the quote authority. The shadow runner has no publication or Paper
writer and always reports `executable_authority=false`. No stream enablement flag,
credential, collection cadence, Stop, pause, quota, campaign, or hold was changed.

## Access and readiness

At 10:26 p.m. Eastern, loading the existing dedicated Production read credential
returned `novig_v3_read_key_unavailable`. The loader checks `novig.json` under
`PREDICT_SECRET_DIRECTORY`, or macOS Keychain service
`prediction-arb.novig.v3.production`, account `market-data-read`. It does not fall
back to the Paper trading key or provision a key. No credential material was
printed. The lead's hosted SSH check was blocked by sandbox `Operation not
permitted`; the earlier hosted missing-key observation could not be refreshed.

Consequently the deployed account's actual `trading::read` scope, Production
provider/location access, `GET /v3/limits` values, real pregame message shapes,
live latency, and a real reconnect are unverified. Zero live comparisons is an
access gap, not evidence of stream conformance.

| Live signal | Witness |
| --- | --- |
| Exact same-sequence comparisons | 0 |
| Comparable mismatches | 0; no comparable live population |
| Intervening sequence changes | 0; no capture |
| Missing coverage | Entire requested live comparison; capture could not start |
| Gap recovery | 0 live |
| Real reconnect | Unavailable |
| Receipt-to-ready latency | Unavailable for both signed paths |

Recommendation: retain REST authority. The protocol fixtures support starting a
bounded shadow capture when the dedicated credential and provider access exist.
They do not support promotion of stream data to executable authority.

## Implementation and evidence

`app/collection/novig_v3_stream.py` now decodes the documented `orderId` snapshot,
`orderId`/`outcomeId` add, and partial-fill `update` with `remaining`. Partial fills
preserve the maker's queue position. Unknown documented update/remove IDs outside
a truncated snapshot are ignored. Retained legacy fixture spellings remain
unambiguous. Batches remain atomic, both sequence channels remain independent,
null optional channels are accepted, and malformed quantities revoke the image.
When the original worst retained price level on an outcome depletes, the book
is withdrawn even if better levels or a new deeper order are known. The next
retained level is uncertain; if all levels deplete, an unseen deeper order could
be best. Boundary depletion has its own counter, separate from mismatches.

`app/research/novig_stream_shadow.py` is an isolated research runner. It accepts
at most 12 exact linked main pregame moneyline, spread, and total subjects, and
requests 20 complete price levels. It compares reciprocal top asks and ordered
maker quantities at the corresponding book sequence in the same connection
generation, including event, kickoff, outcome set, line, phase, fee, and void
terms. Retained sequence images are capped at 96 images and 4 MB. Successful
exact matches, comparable mismatches, intervening sequences, and missing coverage
are separate counters. Receipt-to-ready clocks remain separate for REST and
stream; transport heartbeat/ack receipt never updates the book clock.

A gap withdraws affected images and requests a covering authoritative snapshot.
Pending deltas only raise the minimum covering sequence and cannot restore
continuity. Reconnect creates a new generation and requires a fresh subscription
snapshot; old-generation sequences are never compared. Lifecycle changes and
observed provider locks withdraw the pregame image. Exact fresh pregame catalog
metadata and another snapshot are required to resume. Kickoff is terminal for
that pregame subject. Idle recovery requests are bounded and paced; the runner
makes at most three connection attempts and runs for at most 1,800 seconds.

The signed `GET /v3/limits` response supplies the watched-market cap and separate
`read` and `stream` capacity/refill schedules. The local model starts with an
empty burst and uses one tenth of the reported refill because keys share their
subaccount's buckets. Upgrade costs 32 tokens; book subscribe/snapshot costs 16
per market, capped at provider capacity as documented. A 429 stops the capture
without retrying ahead of `Retry-After`; provider status and bounded error codes
remain visible. Unknown limits fail closed. Collection Stop and Novig source
pause are read from the existing database through read-only transactions before
provider requests and stream frame processing. The caller may supply that same
guard when running fixtures. The runner never changes those controls.

Focused command:

```sh
.venv/bin/python -m pytest -q \
  tests/test_novig_v3_stream.py \
  tests/test_novig_live_fee.py \
  tests/test_novig_stream_shadow.py
```

Result: **43 passed**. Fixtures cover the documented nonempty snapshot and
partial fill that previously failed, ordered same-price makers, atomic rejection,
untracked orders, depth depletion, covering gap recovery, pending-delta floors,
reconnect generation isolation, each lifecycle reset, optional null channels,
all three market families, exact ask/depth matches, mismatches, intervening
sequences, missing identity coverage, subscription and budget bounds, heartbeat
separation, concrete provider 403 scope failure, and signed read-only REST plus
WebSocket subscription. All provider traffic in these tests uses fixtures.

## Operator replay

Use the installed collector's ordinary secret and database configuration. Supply
a JSON list of reviewed exact subjects; each item has `linked: true`,
`main: true`, and the unchanged signed catalog `event` and `market` objects. The
market must be full-game, reciprocal, open pregame, and match the event's exact
kickoff. Select linked moneylines, spreads and totals where available. Export
those subjects from read-only evidence; do not create a trading nomination.

```sh
.venv/bin/python -m app.research.novig_stream_shadow \
  --subjects /existing/private/evidence/linked-pregame-subjects.json \
  --seconds 300 \
  --output .local/novig-stream-shadow-20261219/production-shadow.json
```

The runner reads the dedicated key, honors Collection Stop/source pause, checks
limits, and writes only its research report. A blocked report retains the exact
safe failure reason. A successful run still requires review of the comparable
population, unmatched sequence coverage, family coverage, two latency series,
provider limits, and actual reconnect witness before making a readiness claim.
The full-size Paper send and reconciliation belong to the independent disposable
Paper fixture; this runner never sends orders.

## Official protocol sources

- [Book snapshots, delta identities, partial fills, ordering and truncated depth](https://docs.novig.com/api/streaming/book)
- [Connection, budgets, gaps, reconnect and unsolicited snapshots](https://docs.novig.com/api/streaming/connection#gaps)
- [Lifecycle resets and live/pregame transitions](https://docs.novig.com/api/streaming/lifecycle)
- [Signed REST order book and matching sequence](https://docs.novig.com/api-reference/catalog/get-the-order-book)
- [Shared subaccount throttles](https://docs.novig.com/api/throttling)
- [Official OpenAPI: LimitsResponse, BucketLimit, ExchangeLocksResponse and BookDelta](https://docs.novig.com/api-reference/spec-files/openapi-v3.json)
