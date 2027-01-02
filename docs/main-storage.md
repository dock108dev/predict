# Main-first measurement and evidence budget

The new policy bypasses the legacy per-change availability writer. Existing ordinary working heads supply the samples. No additional subscription or scheduled sportsbook request is needed. The sampler reviews a complete current game before it admits a cohort. Its temporary scheduling cache expires when the game leaves the supported slate and can be discarded on restart. Measurements never determine ranking.

## What persists

[Migration 169](../app/storage/migrations/169_main_measurements.sql) adds an allocation baseline, one admission counter per run and game and at most four summary rows per run and game. The collector owns these writes. A partial unique index on paper attempts protects one waiting, checking or filled purchase across venues. Existing grades and stopped runs retain their meaning.

| Time left | Window | Sample spacing |
|---|---|---|
| Over 60 minutes through 24 hours | Early | 5 minutes |
| Over 30 through 60 minutes | Main | 30 seconds |
| Over 5 through 30 minutes | Both | 30 seconds |
| Over 0 through 5 minutes | Closing | 60 seconds |

The first observed qualification, first multiple choice and first admission refusal of each type can advance an update. The actual eligible-game decision clock is independent. The [summary writer](../app/storage/main_measurements.py) counts covered inputs, reasons and sample gaps, including late joins and source interruptions. It records the largest simultaneous qualifying count seen at sampled times or in frozen cohorts. Zero requires a covered eligible comparison. A count describes sampled opportunities only. A gap or omitted line cannot establish a miss or uninterrupted availability.

At most six distinct offer identities per window have detailed histories. Qualification, main role and stable identity prioritize the first sample. The writer keeps the opening and last observed point, ages, price, EV and size ranges, changes in anchor and price, qualifying episodes, and qualification times for sampled lines. Observed seconds count adjacent qualifying points on the same revision without detected gaps. Report missing windows, sample counts and omitted points alongside duration. A sampled last price has no authority as an independent [sportsbook close](sportsbook-close.md). The worker replaces the same compressed summary, dropping trailing line detail with an explicit omission count to stay within 1,536 bytes. Default reports omit detailed line arrays.

At most four changed cohorts per game can use the verification ledger. A cohort above 16 contenders is rejected in full. Detection and result each have a 128 KiB serialized ceiling per member, execution 64 KiB. The original, independent checks, selection, execution and grades survive the loss of all temporary state. The selected comparison joins contenders by the shared episode. The existing grading turn also retains up to 8 KiB of compressed exact-line [closing evidence](sportsbook-close.md) per filled game, with a 24 KiB allowance while pending. A missing or oversized proof leaves ordinary reconstruction available only while sources survive. Save the study ZIP before ordinary receipt retention expires and review missing closes. Only the entry and execution clocks and eligible receipts determine the comparison.

## Allocation and rollover

Migration 174 uses 90% of the configured shared SQL allowance as the outer
Paper ceiling. On the hosted 80 GiB profile this leaves 8 GiB outside Paper,
caps optional windows at 1 GiB and allows up to 71 GiB for retained decisions,
delivery pages and promises to finish work. The separate 8 GiB board retains
its 4 GiB logical snapshot allowance. All writers still share the actual SQL
and disk guards. Check that free space exceeds twice the database size on
both volumes before migration and allow for staging, WAL, backup rotation,
other workloads and the 1 GiB disk floor. The smaller local profiles scale down.

Count physical heap, TOAST and index pages, including stopped deliveries.
Shared tables charge growth from their installation baseline. SQL counts
all pages. Reserve before enrollment under the admission lock, including
outstanding results, late receipts, execution and closing evidence. Save the
choice and mark its whole cohort complete atomically. Old choices retain
the ledger join. A missing late receipt keeps its own reservation. Optional
summaries yield first. Neither exhaustion of that pool nor a failed summary
requires a new period.

Active delivery uses the smaller of 512 MiB and 1/16 of shared SQL. Charge
witness length, keys and 1 KiB per packet or timer. Leave a 4 MiB packet
margin. Committed consumption returns queue space immediately, even if
PostgreSQL reuses the pages later. Ingress reserves 96 MiB plus the ordinary
SQL allowance. Draining checks a smaller 24 MiB margin and still enforces the
physical guards. A stopped owner retains its evidence outside active delivery.

For new excluded detections the insert trigger shares large sportsbook
references by SHA-256 of PostgreSQL JSONB text. It compares the reconstructed
input before saving the smaller projection. The archive is insert-only for
the collector. Read complete originals through `paper_revision_evidence`,
which verifies the digest on retrieval and keeps old rows and linked
admissions readable. No sweep or backfill is needed. Partition drops would
lose protected decisions. Rewriting live tables for vacuum would add a lock
and a second copy without reducing the retained data. Let ordinary vacuum
reuse transient pages. Never delete history to make an admission fit.

For sizing, measure physical deltas over a complete slate including low-fill
hours, divide by elapsed days and compare with both free allocations after
holds. Check [backup overlap](odds-archive-operations.md#coordinated-daily-protection)
separately. For a controlled replay run `scripts/benchmark_paper_admission.py`
through the disposable SQL harness with `PREDICT_ADMISSION_COUNT=1000`.
Verify the before/after restore fingerprints and outstanding reservations.
Repeat mixed publication with `PREDICT_MARKETS_MIXED=focused` and
`PREDICT_MARKETS_REVIEWER=1`. A purchase count cannot bound revision volume.

## Disposable PostgreSQL 16 replay

The storage fixture simulated 24 games with 48 offers and 391 sample times each. Physical size increased 458,752 bytes for 96 windows, including 24,576 bytes of index growth. An additional 10,000 ticks with repeated, oscillating and new lines inside the final interval left the 96 rows, 137,101 compressed bytes and physical size unchanged. A prior larger summary used 2,400,256 incremental bytes due to out-of-line updates. The smaller summaries kept the large-value relation at its initial size. The [regression tests](../integration_tests/test_main_measurements.py) cover cardinality, missing windows, gaps, interruption, pressure and outstanding commitments.

A private size replay then used retained legacy-shaped original and result payloads, synthetic comparisons and grades and a retained execution shape. It measured 7,987,200 bytes of physical growth for 96 two-member comparisons and 1,064,960 more bytes for 96 purchases. The admission charge for those pending comparisons increased by 20,570,112 bytes. That includes 131,072 bytes per outstanding execution in addition to actual growth. These are representative physical storage estimates at 19,115 bytes per observed game, 83,200 per comparison and 11,093 per additional purchase. They do not predict prospective purchase volume. PostgreSQL write-ahead logging in the local replay added approximately 654 KB per observed game, 85 KB per comparison and 13 KB per purchase. Write-ahead log volume does not equal retained table size. The coordinated logical dump includes live rows, with compression, encryption and staging overhead measured separately during release.

A separate run used 96 copies of the integrated, synthetic two-candidate Kalshi decision. The comparison writes added 4,825,088 bytes, the fills and corrected grades added 598,016 and an illustrative 1,434-byte compressed close added 155,648 in total. This is 50,261 bytes per comparison plus 6,229 per fill and 1,621 per close. Write-ahead logging added 49,345, 7,641 and 1,813 bytes per record respectively. The pending execution charge fell when the outcomes arrived. A single book shape cannot predict field sizes.

The scenarios below use the larger legacy-shaped physical measurements and add the full pending close allowance per fill. They assume completed checks. Additional outstanding comparisons, interrupted requests and other activity can exhaust the admission pool sooner.

| Illustrative day | Games | Two-member comparisons | Fills | Daily MiB | 30-day MiB |
|---|---:|---:|---:|---:|---:|
| Typical scenario | 24 | 10 | 5 | 1.40 | 42.03 |
| Busy scenario | 48 | 30 | 15 | 3.77 | 112.97 |

The busy scenario splits into 26.25 MiB summaries and 86.72 MiB evidence and close allowances over 30 days. Larger cohorts, incomplete checks, concurrent readers pinning pages, actual books and backup compression can materially change these estimates. Cap enforcement takes precedence over projections.
