# Rehearse database and archive recovery

Use a trusted, private local Docker engine, the Python 3.14 development
environment, a trusted Predict custom dump at migration 166 or later with
paper observations, and verified closed odds shards. Keep the input and
output under a private directory with adequate capacity for the database,
indexes, WAL, temporary copies and existing evidence. Do not configure
a production Docker context, mount a project database or start services.

## Retrieve matching material

1. Record the simulated incident in UTC before retrieval. Choose a local
   pre-migration dump by its snapshot time. Compare its SHA-256 to the
   stored source record. For an independent offsite copy, follow
   [off-host restore](odds-archive-operations.md#off-host-restore) through
   authentication and decryption on the recovery machine. Use read-only
   object access, verify the checksum sidecar, size and transfer receipt
   and keep credentials off command lines. For migration objects the
   filename identifies the plaintext digest. Check that digest and compare
   the two dumps byte for byte. A later upload can contain an older backup.
2. Restore closed shards with their original `feed/YYYY-MM-DD/hash.jsonl.zst`
   paths and their separate **compressed** SHA-256 receipts. Select at least
   one for each available source from the same recovery horizon. Document
   missing sources and any gaps. A sample establishes readability only.
3. Load the database image pinned in [Compose](../deploy/compose.yml).
   Build the trusted web image at the intended application revision or use
   its existing digest. Capture exact image IDs. The rehearsal never pulls
   images. Keep the incident, copies, digests and reports private.

## Establish one recovery point

For a planned read-only exercise, bracket the cutoff with two inventories
of the collector state, original responses, market packs, source controls
and archive paths. Record file identity, size, nanosecond modification and
change times. Pre-read changing files into private memory within the bracket.
Reject a changing set, a nonempty SQLite journal or WAL, missing members,
links, partial transfers or failed integrity checks. Never hold a writer lock
through a network transfer. A raw copy of a changing [SQLite database](https://www.sqlite.org/howtocorrupt.html)
can mix pages from different commits. Use a consistent backup mechanism
when stable input cannot be established.

Inside that bracket take a read-only repeatable-read
[PostgreSQL snapshot](https://www.postgresql.org/docs/16/functions-admin.html#FUNCTIONS-SNAPSHOT-SYNCHRONIZATION).
Keep the exporting session open until
[pg_dump](https://www.postgresql.org/docs/16/app-pgdump.html) imports its
`--snapshot`. Use bounded lock waits. Save the source row counts and sorted
row hashes using the checkpoint probe's encoding. Bind the UTC cutoff,
software revision, schema, dump and external file digests to the same
protected record. Recheck file identities through transfer, including any
reused objects. Never substitute later files or grades. Identify newer
activity separately. A one-time exercise does not change scheduled backups.

On isolated copies verify all of the following before declaring coverage.

- Recompute the active provider window from its initial usage, adjustments
  and resolved charges. Compare with the last meter and subsequent charges.
  Include held, overrun and interrupted obligations across windows. Check
  request, reservation, pull and original-response identities, any staged
  publication and the separate legacy quota ledger. Preserve uncertain
  dispatch, account restrictions and every Stop or pause.
- Match every packed market pull to the restored manifest by pull, batch,
  content hash and raw and compressed sizes. Check original-response packs,
  archive membership, staging totals and closed-day offsite coverage
  separately. Compare actual native prices and sizes with the restored
  offer and snapshot revision. Status-only rows cannot witness a quote.
- Match frozen attempts, outcomes, observation identities, study settings,
  commands and grants against the source. Have a second operator repeat
  the procedure from the same protected inputs. Retain the measured age of
  each source, rejected inputs and reconciliation gaps. Without an intact
  independent copy, recovery from host loss remains unproven.

## Run each copy independently

Set `DUMP`, `PLAINTEXT_SHA256`, `WEB_IMAGE`, `INCIDENT`, `SHARD` and
`COMPRESSED_SHA256` to the verified values. Include the time zone offset.
Repeat `--shard` with each additional path and digest. Start in the checkout.

```sh
umask 077
.venv/bin/python -B -m scripts.rehearse_restore \
  --dump "$DUMP" --sha256 "$PLAINTEXT_SHA256" --web "$WEB_IMAGE" \
  --incident "$INCIDENT" --shard "$SHARD" "$COMPRESSED_SHA256"
```

The [runner](../scripts/rehearse_restore.py) creates fresh data and socket
volumes on a local Unix Docker endpoint. It accepts no database URL.
[Docker network isolation](https://docs.docker.com/engine/network/drivers/none/)
and a disabled TCP listener keep the recovered state offline. The only app
process is a [probe](../scripts/restore_checkpoint.py) with no provider
configuration. It checks the cluster marker before migration. PostgreSQL
loads in [one transaction](https://www.postgresql.org/docs/16/app-pgrestore.html).
Replica mode applies only during restore. Use trusted dumps because restore
can execute code. Reject unknown sources even if their own checksum matches.

Reject a failed run or incomplete report. Compare the two reports' dump
hash, protected fingerprints, applied checksums, app counts, controls,
grades, unresolved orders and archive staging totals. Require zero pending
migrations after upgrade, successful interrupted transaction rollback,
rejection of the misconfigured client and matching ordinary reads through
the original role after restart. Retain failures. The runner removes only
its disposable containers and volumes on exit. If killed, identify its
exact resources before any manual cleanup. Never prune unrelated volumes.

## Interpret the result

`verified_seconds` measures local verification through application reads.
`elapsed_seconds` includes the failed replacement probe and restart.
Add retrieval, decryption, provisioning and any operator work separately.
Compare each `age_seconds` to independent activity records. A quiet period
can increase the age of the last observation. A clock alone cannot count
lost observations. An empty grade population tests no settled outcomes.

A verified database does **not** authorize dispatch. Reconcile current
provider windows, charges, interrupted obligations, outstanding reservations,
holds, pauses, Stop choices, execution controls, original receipts and
remaining archive work from their own protected stores. A PostgreSQL dump
does not include the collector's SQLite accounting ledger. If any required
checkpoint is unavailable, keep replacement workers offline and escalate.
Follow [collection ownership and recovery](hetzner.md#collection-ownership-and-recovery)
and [rollback guidance](odds-archive-operations.md#rollback-preserving-collected-evidence).
Never overwrite newer records to match an older dump.

After a backup format, role, migration, image or retention change, repeat
with a second engineer. Privately record the last successful date, inputs,
coverage gaps, times and evidence path. Run
`.venv/bin/python -m pytest -q tests/test_rehearse_restore.py` to check the
failure controls without reading any private artifacts.
