# Reading collection and archive health

Open **Admin → Archive queue and gaps**. A running collector can coexist with delayed exports. Check source receipts separately under **Collection controls → Diagnostics → Sources and publication**. The storage view reads PostgreSQL only when expanded and refreshes with Operations. It never sends a provider request or starts an export.

```mermaid
flowchart LR
  A[Collector] -->|renew| B[(Runtime row)]
  C[Owner controls] -->|acknowledge| B
  A -->|admit| D[(Current prices)]
  D --> E[Markets and Games]
  A -->|shadow changed quote| F[(Archive stage)]
  A -->|record skip| H[(Feed counters)]
  F -->|claim| G[Archive worker]
  G -->|verify and acknowledge| H
  G -->|remove verified batch| F
  B --> I[Admin collection]
  B --> J[Collector probe]
  F --> K[Admin storage and activity]
  H --> K
  F --> L[Archive lag probe]
```

## Which record answers each question?

| Signal | Writer and identity | Consumer, expiry and preservation |
| --- | --- | --- |
| Process availability | [RuntimeState](../app/collection/runtime_status.py) renews the runtime ID and heartbeat. | [Deployment](../deploy/check-health.py) requires running and a heartbeat in the shared eight-second window. Admin also recognizes starting. A future heartbeat fails. A restart changes the runtime ID. |
| Dispatch and pauses | The collector commits acknowledged owner controls, dispatch and source pauses in the runtime row. | A deliberate Stop or disabled configuration can pass the process probe. Unexpected missing dispatch or a stored calculation error fails it. Preserve Stop, pauses, reservations and holds on restart. |
| Price freshness | [Runtime readers](../app/collection/runtime_status.py) reconcile current source state, accepted receipts and persisted interruption times. | Inspect each feed's attempt, accepted receipt and publication times. A heartbeat alone never renews quote authority. Derived screens must use their own offer clocks. |
| Archive admission and capacity | [Shadow recorder](../app/storage/odds_archive.py) writes content-addressed stage rows and usage in the admission transaction. Disk and SQL headroom can constrain writes before the 64 MiB staging ceiling. | Admin displays current staged bytes and one oldest record ID prefix. The full ID on the progress element and the storage response match the staged ID. A full queue can still have a young head. |
| Queue age and progress | [Exporter](../app/storage/odds_archive_export.py) claims exact row IDs. PostgreSQL computes age from the oldest receipt. A successful read-back and acknowledgment remove those rows and advance verified counts and timestamps. | Admin warns after 15 minutes plus the 30-second check interval. The release lag check fails above 1,800 seconds. Mount and database errors independently fail the probe. A pending batch can be in progress or awaiting retry. |
| Gaps and recovery | The recorder increments skipped counts and first/last gap times per feed. These counters survive process replacement. | The [storage report](../app/research/storage_status.py) and [activity response](../app/collection/activity_mode.py) use the same projection. Missing history is unknown. A later verification on the affected feed proves subsequent export activity only. Counts include recorded refusals and can omit unrecorded losses. |
| Decisions and outcomes | The collector and grading workers retain observations, first attempts, and later grades in separate records. | Experiments reads the retained run and matching decisions. Queue status and worker restarts do not rewrite study history or authorize a second attempt. |

## Respond to an alert

- **Unavailable or dispatch blocked.** Check heartbeat, supervisor logs, source ownership, pauses, unresolved cleanup and account limits first. Preserve owner settings. Do not resume a stopped collector to clear an alert.
- **Delayed or full.** The archive operator checks destination identity, remaining space, permissions and failed batch logs. Compare the oldest ID, queue size and last successful export across reads. A later success on another feed cannot establish recovery for the affected feed. Never delete staged rows to clear a warning.
- **Empty with prior skips.** Report the recorded interval and count separately from current service state. There is no durable exporter error log in this status response. Check the worker logs for exact failure times and the deployment probe for mount access. Neither a successful read nor an empty queue proves continuous coverage.

Use the [archive runbook](odds-archive-operations.md) for verified recovery. Exercise the read-only journey with the [disposable SQL harness](development.md#focused-checks) and `browser_tests/test_receipt_audit.py::ArchiveHealthBrowser`.
