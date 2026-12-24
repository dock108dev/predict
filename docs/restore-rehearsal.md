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
