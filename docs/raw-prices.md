# Raw prices and original inputs

Open **Data → Market history** to find saved markets by sport, date, venue or
book. Open a game or market and choose **Odds pulls** to see which collection
attempt supplied its evidence. An accepted receipt can remain visible even
when original body retention or the independent research save was refused.
Use **Captures** for frozen evidence. The **Upcoming games** view covers
current main lines. [Workspace Data guide](personal-data-workspace.md#data)

The catalog keeps provider, original bookmaker and represented venue
separate. For example, SGO's `polymarket` bookmaker ID remains available
when the venue is displayed as Polymarket US. Missing values remain unknown.
Use the exact quote inspector and its export for the input, fee and result
revisions the app shows.

The retired `/raw-odds` bookmark redirects to Data with supported filters.
Legacy `/research` bookmarks carrying a book or another catalog filter also
open Data. A standalone `/research` bookmark opens Paper Trading.

Original SGO HTTP-200 responses are separately retained by
`app/collection/original_receipts.py`, outside normalized ingress. The store
retains up to 128 MiB compressed and 16,384 receipt records with no automatic
eviction. Safe scope, receipt clock, parser
version and body SHA-256 link raw bytes to normalized facts. Byte/count/disk
refusals record gaps without another provider request or changes to accounting.
Existing normalized history cannot reconstruct response bytes discarded before
this feature. Received unsupported fields and never-requested markets differ.


Raw-price API reads can return last-known and unusable observations with
explicit states even when matching or a fee input is unavailable. Receipt
time, source time, write time and synchronization describe different facts.
A refresh does not renew the source quote clock. A calculation overlay
keeps its own inputs and clocks. [Calculation limits](benchmark-ev.md)

## Price interpretation

Polymarket's Long bid supplies the complemented Short ask and its quantity; a
separate Short bid is labeled as not supplied. Kalshi complemented asks retain
the opposite bid as their basis. Polymarket spread sides retain their signed
lines; Kalshi scoring predicates are labeled as thresholds. These presentations
do not invent separately received ladders or settlement equivalence.

## Read lifecycle and API

`app/dashboard/raw_price_api.py` owns the read lifecycle and
`app/storage/raw_prices.py` owns selection and projection. The routes are:

| Route | Purpose |
| --- | --- |
| `GET /api/raw/prices` | Filtered captured page and continuation token |
| `GET /api/raw/inputs` | Selected original book inputs |
| `GET /api/raw/calculations` | Captured calculation overlay |
| `GET /api/raw/failures` | Retained unusable inputs and reasons |
| `GET /api/raw/export` | Stream original retained data |
| `DELETE /api/raw/read` | Release a captured read |

The raw-failure list, exact detail and export each use the same 24-hour
receipt-time cutoff. Scheduled maintenance removes expired failure frames in
bounded batches. Accepted original receipts and frozen research evidence use
their own retention policies. `HEAD /api/raw/export` and HEAD on the dated
offers export return 405 without opening a download or running its query.

List pagination uses a repeatable-read, read-only transaction. At most eight
snapshots remain open for 120 seconds each. Filters are bound to the token;
changed filters or expired tokens require a refresh. The reader rechecks live
runtime authority while paging. Failed SQL reads discard their snapshot;
refresh, release and shutdown close it. The API also bounds concurrent work and
SQL execution time. Capacity refusal is visible rather than a truncated success.

`tests/test_raw_prices_sql.py` exercises raw reads against disposable
PostgreSQL. See [development](development.md) for the test workflow.
