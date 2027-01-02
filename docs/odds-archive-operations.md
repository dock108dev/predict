# Odds archive deployment and verification

Monitor/Live deployment enables archive capture. The collector continues publishing prices and
calculations while the archive runs. The export worker uses the PostgreSQL Unix
socket and a persistent POSIX filesystem. It has no
provider credentials or network access.

Long-term history covers only pregame observations. The personal deployment's
`deploy/configure-retention.sh` supplies a persistent host directory when no
owner destination exists. This has no off-host backup and finite host capacity;
the off-host setup below remains the durable backup recommendation. Never
describe local files as protected from host loss. Activate capture after
the destination marker and filesystem behavior verify. The collector keeps in-game prices for the
working desk and exact evidence for saved or pinned inspections.

Every Monitor/Live capture retains its run provenance, source witnesses and
fee/calculation evidence, including unchanged inputs. Verified archive files
have no TTL deletion. `python -m app.storage.odds_archive_export --flush` exports
and verifies currently staged rows once without waiting for the normal shard age.

## Compact older shards on the server

The archive service checks for cleanup every five minutes and waits for
normal exports to drain if staging is backed up. It processes at
most 64 files and 32 MiB of compressed input per turn. Discovery reads up to
eight small directory pages per turn and saves its place across restarts.
It selects UTC receipt
dates at least three calendar days old and files last written at least 24
hours ago. Each successful conversion preserves the original uncompressed
JSONL, shard identity, receipt clocks and row digests. It publishes and
verifies the smaller zstd file before unlinking its redundant gzip copy.
The same shard can be read throughout the conversion. Replay and census
accept either encoding and count a shard once. If conversion finds conflicting
or corrupt bytes, it reports the file and preserves the source.

Run these commands from `/srv/predict` to inspect or apply one batch. With
`--compact` alone, the command reports candidates without writing anything.

```sh
docker compose --env-file archive.env --env-file current-images.env exec -T archive     python -m app.storage.odds_archive_export --compact
docker compose --env-file archive.env --env-file current-images.env exec -T archive     python -m app.storage.odds_archive_export --compact --apply
```

The last applied report is `/archive/.predict-archive-compact.json` in the
archive container. It records the exact input, output and saved bytes, plus
the number of directory entries visited, per-shard errors, and whether the
traversal reached the end of all feeds. `shard_files` counts paths encountered
in this turn. An unreadable partition is reported and retried on the next
traversal. Entries added or moved during a traversal can be picked up on a
later one. Export verification counters remain cumulative;
use the filesystem or the archive census to measure space now. On a
workstation using Python 3.11–3.13, install the `archive` extra to read
zstd shards. Python 3.14 includes the codec.

To suspend scheduled compaction, set
`PREDICT_ODDS_ARCHIVE_COMPACT_INTERVAL_SECONDS=0` in `archive.env` and
recreate just the archive service. For a rollback to a gzip-only image,
first suspend compaction and use `--restore-gzip --apply` repeatedly with
the current image. Restore requires room for the expanded gzip files. Verify
the archive directory contains no remaining `*.jsonl.zst` files before
switching the reader. For example, `find /archive/v1 -type f -name '*.jsonl.zst' -print`
inside the archive container should exit successfully with empty output after
the workers have finished. A bounded one-turn report can be empty mid-traversal.
A mounted off-host archive remains usable with the same commands. Compaction
reduces storage per receipt. Set capacity for the remaining archive growth
when provisioning a destination.

## Run verified R2 uploads after deployment

Predict's server can upload independently of the GitHub Actions runner. A
successful guarded deployment refreshes the installed uploader from the verified
web image and queues its systemd service without waiting for network transfers.
The timer also starts the job hourly at minute 37 UTC. A pending protected
pregame capture takes priority. This upload job preserves the local copies and
reports checksum mismatches as failures.

Read the latest result with `sudo python3 /srv/predict/r2/uploader.pyz --status`.
`completed` means every selected lane finished its bounded work. `deferred`
means work yielded before completion. `partial` preserves completed siblings
or verified objects whose remaining work yielded. `pending_maintenance` includes
verified transfers with a vacuum or replacement backup still due. These states
allow the timer to retry normally. `blocked` requires attention to a safety
check, such as retention verification. `failed` records an operational error.
The report retains per-lane reasons and receipts for successful uploads.

The server requires a private bucket-scoped R2 key in
`/srv/predict/r2/credentials.json`. This is a root-only file containing
`endpoint`, `bucket`, `access_key_id` and `secret_access_key`. Install only
the public recovery certificate on the server at
`/srv/predict/r2/recovery.crt`. Store its private key with the operator's
recovery material. Bootstrap the timer once with `deploy/offsite/install.sh
--enable` from the checked release. Disabling `predict-r2-upload.timer`
also disables the release's upload trigger.

The job prioritizes the newest usable pre-migration dump if it has never
been uploaded or its remote pair was retired while still required. Otherwise
each run can upload one older local dump that needs off-host verification.
It also keeps one consistent online PostgreSQL dump per UTC day. The online dump uses a PostgreSQL
snapshot so it can proceed during an ordinary deployment. OpenSSL encrypts the dumps before upload
using AES-256-GCM and the recovery certificate. Transfer retries use the
same sealed bytes. Encrypted dumps larger than 4 GiB use the original key
followed by numbered parts starting at `.part-0001`. The receipt covers the
full ordered ciphertext. Use the current restore tool with its trusted digest.
Check inventory plus all missing parts and the sidecar against the existing
peak allowance before transfer. The old recovery point must coexist with its
replacement. Rotation requires verified readback and recorded intent before
retiring any part. On partial retirement the absent first part indicates
cleanup can resume. A missing or damaged replacement blocks retirement.
Budget for a local temporary part and the ordinary backup floor. The worker also uploads closed UTC days of routine odds
history in small batches as canonical zstd shards. It verifies every remote
object by downloading and hashing the full payload. Each database backup has
a verified SHA-256 sidecar in R2. A missed or failed upload
stays pending for a later run.

The host keeps the two newest usable pre-migration dumps for immediate rollback.
The uploader removes an older usable local dump after verifying the encrypted
object and checksum in R2 and rechecking the local archive identity under the
deployment lock. If an older local dump's off-host copy already expired, the
uploader sends and verifies it again before removing the local copy. Unpublished,
invalid, and unverified dumps stay on disk. The job reports reclaimed filenames,
their corresponding R2 keys, and older local files still waiting for verification.

By default R2 retains three verified recovery points across daily and migration dumps,
including the newest verified daily when available. The older migration copies
remain subject to this rotation.
Before retirement, reverify the retained ciphertext against its associated
checksum. An equal-length corrupt object fails that check. Keep questionable
legacy migration dumps outside rotation and preserve the files and receipts for
follow-up. The local job receipt records retirement progress so an interrupted
deletion can resume safely. If upgraded evidence leaves fewer than three
complete replacements for a pending retirement, a new verified backup can
fill that gap before the job deletes anything. A current integrity failure
blocks uploads and deletions. The result records the blocking reason and the
last successful verification time from an eligible upload receipt. Odds
archives and database backups share the R2 storage budget.

### Latest-only remote database retention

When the owner selects the latest copy only, first check the existing ledger and
remote pairs under the normal upload lock. Keep this output private.

```bash
sudo python3 /srv/predict/r2/uploader.pyz --retire-database preview
```

Review `would_keep`, `would_retire`, unqualified receipts and any deferrals.
The preview opens the ledger read-only. It verifies each proposed retirement
and replacement against the complete remote bytes and sidecars. Resolve
mismatches before proceeding. Enable this policy only by installing the
private root-owned file `/srv/predict/r2/database-retention` containing
exactly `latest`. The next database job applies the policy. For a separate
retirement before enabling coordinated uploads run the following command.

```bash
sudo python3 /srv/predict/r2/uploader.pyz --retire-database apply
```

This mode can retire pre-existing offsite database pairs, including formerly
pinned ones. It preserves the latest daily and the last coordinated point
when a newer database-only fallback exists. A confirmed coordinated copy
supersedes a plain daily from the same date. A migration stays protected until a strictly later
qualified recovery point exists. Every retirement requires a complete
replacement. Interrupted deletions resume under the same checks.
Neither command creates uploads, changes the local migration rollback policy,
nor removes original evidence, market packs, odds shards or receipt history.
Removing the policy file restores the default for future runs. Previously
retired daily objects stay retired.

**Recovery order.** Use the final write time in the validated immutable
migration file identity, retained even after local reclaim. For a daily or
coordinated dump, the uploader records the UTC job start before publishing
the sealed spool. This is a lower bound on the snapshot time. Retries keep
that bound. For older daily spools and receipts use midnight UTC on the
key date. Keep ties. Conflicting or unreadable migration timestamps cannot
displace another point. A later capture can supersede an undated, validated
dump once it is later than even that dump's verification time. Leave
unqualified archives for private review.

**After an incorrect retirement.** Check the deployed uploader, timer,
private `--status` report, local pair and receipts. A retired row is history.
If the newest validated local dump lacks an active copy and no later point
covers it, the next normal job encrypts it again and verifies both objects.
A late backfill can be reclaimed locally after verification and retired
in that same run. A busy deploy lock leaves the pair for retry. Compare
the local SHA-256 to the migration key and verify the complete ciphertext
and sidecar against the current receipt. A new encryption can change the
ciphertext digest. Check the next run for repeated transfers. On a mismatch
or capacity refusal preserve the sources, spool and ledger. Investigate the
reported block without deleting objects or raising the peak allocation.

### Coordinated daily protection

The optional coordinated daily runs on the next eligible job, including
when a plain daily has already succeeded on that UTC date. The hourly
timer and pre-migration jobs still apply. Under default retention, before
the first coordinated run the uploader records the existing active offsite backups
and local migration files separately from the rolling three. Fallback
and deactivation preserve that baseline. The rotation also keeps the
latest verified coordinated point when newer database-only copies
arrive. Never downgrade this uploader to a version unaware of those
protected records. Leave the operator setting absent unless the
following preflight is satisfied.

Verify the account allocation, storage class, other usage, operations and
growth through the next capacity review. Include every retained copy,
the configured rolling count and the incoming ciphertext and checksum
before retirement. Allow room for fallback and migration overlap. Check
the local dump runway separately. Never count a future deletion as free
space. Recheck the actual inventory after a confirmed retirement.
`/srv/predict/r2/coordinated-budget-bytes` is a private operator file
containing the approved peak bucket allocation in decimal bytes after
reserving growth and other usage. The timer checks a complete bucket
listing and sealed length before every database upload, including
fallbacks and migrations. The last configured limit persists after
coordinated capture is disabled.
An over-budget upload stays pending. This checks a byte limit only. A bucket listing cannot prove account-wide billing
headroom. Without the file the scheduled job retains the existing
database-only behavior.

Coordinated capture requires PostgreSQL 16 tools built with zstd support
on both the writer and recovery host, and GNU `timeout` in the database
container. The custom dump and newly compressed envelope members use
zstd level 1 to reduce CPU time on the shared host. Already compressed
odds shards retain their exact bytes after validation. Check the size of the encrypted result
before transfer. Existing database-only backups retain their original format.

The ten-minute capture deadline covers all attempts and the dump. The
container also bounds the dump by the remaining time, since ending a Docker
client alone can leave its process running. Control queries have a ten-second
limit. The table fingerprints have a transaction-local 45-second statement
limit, with the one-second lock limit unchanged. If a writer changes inputs
during the initial inventory, the job can start over twice before streaming
any data. Each retry rechecks protected capture and takes fresh inventories,
controls and a new snapshot. Persistent changes still fail closed.

Read `database.checkpoint_seconds` in the uploader status for the last run
that attempted capture. The capture total includes inventory, original checks,
table hashes, member writes and the dump. Reference verification runs after
sealing with a separate deadline. Compare the phases and check the server log
for a failed query before retrying. A database-only fallback leaves the
coordinated recovery point outstanding.

With the file present the uploader brackets one PostgreSQL snapshot
with stable file inventories. The same encrypted envelope includes the
custom dump, source row fingerprints, accounting, controls, retained
originals, receipt manifests, personal state, staging and current or
unreceipted shards. Its authenticated index identifies immutable closed
shards and market packs by key, size and SHA-256. Keep those objects
available. Before publication the uploader hashes each dependency with a
full GET. It caches the digest only when a conditional GET confirms the
listed ETag. A changed or unavailable ETag requires another full read.
Budget the initial readback and normal turnover before activation.
Off-host restore independently verifies every dependency from its bytes.

If capture fails before transfer, the normal encrypted database daily
can proceed subject to its existing checks. Later jobs retry the
coordinated capture without resending a verified plain daily. The
coordinated lane still reports failure until it succeeds. An ambiguous
transfer keeps its sealed spool and
original digest for retry. Never regenerate a second copy for that UTC
date. Removing the operator setting leaves pending transfers untouched.
An older pending spool can delay a new dump when it consumes the local
disk runway. Restore connectivity, reconcile the exact receipt and
recheck capacity without deleting backups.

Run the documented `--status` command independently of the timer. A
nonzero exit marks a failed or blocked job, missing or overdue coordinated
point, or a database-only daily still awaiting coordinated coverage. The latest verified UTC day comes from the receipt
ledger even after an unrelated job. `due` means yesterday's daily is
still the latest. `overdue` means at least one complete UTC day elapsed
without a new point. Inspect the timer, journal and per-lane report for
missed starts, failures and deferrals. Freshness cannot establish restore
success. Follow the [coordinated restore procedure](restore-rehearsal.md#restore-a-coordinated-daily).

## Verified market and original evidence

The retained Market archive packs the oldest eligible terminal snapshot
bodies in bounded batches. The archive leaves one authoritative query path
by pull ID and verifies the canonical body digest on every historical read.
The PostgreSQL index preserves the exact compressed and canonical byte
counts. Receipt membership, pull and scope rows, the checkpoint DAG, frozen
paper decisions and grades remain online. The original-response archive
packs gzip bodies with their exact manifest entries and leaves their lookup
index in each SQLite manifest. It keeps the current discovery and capture
horizon in the hot stores.

After the guarded schema release, stage and verify one batch from each
owner before enabling reclaim. Run on the host as the existing backup
operator. The uploader yields to the existing protected-window check and
measures backup and archive filesystem capacity. The existing R2 transport
reads back and hashes the full object.

```sh
sudo python3 /srv/predict/r2/uploader.pyz --only market
sudo python3 /srv/predict/r2/uploader.pyz --only originals
```

Open a saved market, its receipt audit, and its exact export. Also replay a
frozen decision with its grade. Once those readers match, reclaim one
verified batch and rerun the same reads. The database records verification
before atomically removing the online bodies. PostgreSQL vacuum runs in a
separate step so freed TOAST space can be reused. Check the reclaimed
accounted bytes, vacuum statistics and subsequent archived-body allocation
as new captures commit. If a running SQL reader keeps the deleted bodies
visible, the vacuum status stays pending and the next pass retries the
same batch. Verified originals commit their archive pointer
before removing hot files. An interruption retries the same pack.

```sh
sudo python3 /srv/predict/r2/uploader.pyz --only market --reclaim-market-evidence
sudo python3 /srv/predict/r2/uploader.pyz --only originals --reclaim-original-evidence
```

After matching hosted readback, the existing timer can process these lanes
when their `market-evidence-enabled` and `original-evidence-enabled` files
are present under `/srv/predict/r2`. The corresponding
`market-evidence-reclaim` and `original-evidence-reclaim` files enable
reclaim. Withhold the reclaim files during reader qualification. Remove the
reclaim files to pause retirement if a batch differs or a historical reader
fails. The archive retains the verified local packs for online historical
reads. If a pack is unavailable, restore its exact SHA-256 through the
uploader's `--restore-key` command and install it at its existing keyed path.
Keep the SQLite manifests and PostgreSQL archive index with their backup
state. Maintain free space for both the local archive and backup spool.

```sh
systemctl start predict-r2-upload.service
systemctl list-timers predict-r2-upload.timer
journalctl -u predict-r2-upload.service -n 30
python3 /srv/predict/r2/uploader.pyz --status
```

### Off-host restore

For a coordinated daily use the [bundle procedure](restore-rehearsal.md#restore-a-coordinated-daily).
For a database-only restore check, obtain the object key and SHA-256 from the verified
off-host sidecar and confirm they match the upload receipt. Download into a fresh path with
`python3 /srv/predict/r2/uploader.pyz --restore-key KEY --sha256 SHA --output FILE`.
For a database object, decrypt off the server with the matching certificate and
private key. From the recovery checkout, use the existing `stream` Python
extra. The helper reads the uploader's encrypted chunks incrementally, checks
the AES-GCM tag and publishes a private dump after authentication. This also
supports dumps too large for OpenSSL's `cms -decrypt` command to buffer.

```sh
uv run --extra stream python scripts/decrypt_predict_backup.py \
  --input backup.dump.cms --output backup.dump --certificate recovery.crt --key recovery.key
pg_restore --list backup.dump
PGOPTIONS='-c session_replication_role=replica' \
  pg_restore --exit-on-error --single-transaction --no-owner --no-privileges \
    --dbname "$DISPOSABLE_DATABASE_URL" backup.dump
```

Use an empty disposable PostgreSQL 16 database and a disposable superuser URL
for the rehearsal. Trigger suppression applies only to the load of persisted rows.
Verify with normal connection settings after the load. Compare applied migration
digests, saved campaign and replay hashes, first decisions, staged receipts and
Stop/pause authority against the recovery point. Check that a selected record can
be reopened through the matching app revision. Reapply the qualified runtime SQL
roles before starting services on a fresh host.

The PostgreSQL archive is separate from the collector's provider ledger, account
windows, quota, reserved work, holds, originals and staging. Preserve the newest
available protected state from each store. Keep dispatch stopped until checked
checkpoint and source receipts reconcile with staged work and ledger entries.
Resolve or hold every ambiguous charge, preserve pauses and Stop, and verify the
account window and available headroom before resuming under the saved policy.
An uploaded closed-day odds shard can be downloaded to its corresponding path
under a separate archive root for replay.

## Set up the off-host destination

Provision a private NFSv4 export on a separate host or equivalent durable POSIX
storage. Give application UID and GID 10001 read and write access to the export
root. Restrict access to the participating hosts and protect the transport using
the private network or VPN. The destination must support hard links, file and
directory fsync, and read-after-write from the collector host. Use a server-side
durable export and backup policy. NFS authentication, routing and any mount
credentials belong to the host, outside Compose and the provider secret mount.

On the application server, create and persist the mount using the actual server and
export. Use the following values in the host's mount unit or fstab.

```sh
sudo install -d -m 0750 /srv/predict/odds-archive
sudo mount -t nfs4 -o hard,nosuid,nodev,noexec ARCHIVE_HOST:/predict /srv/predict/odds-archive
mountpoint -q /srv/predict/odds-archive
findmnt -n -o TARGET,SOURCE,FSTYPE --target /srv/predict/odds-archive
```

Set a unique marker on the **remote export root**. The deployment configuration
must use the same exact string.

```sh
archive_id=$(cat /proc/sys/kernel/random/uuid)
printf '%s\n' "$archive_id" |
    sudo -u '#10001' tee /srv/predict/odds-archive/.predict-archive-id >/dev/null
sudo -u '#10001' sh -c '
    set -eu
    probe=$(mktemp /srv/predict/odds-archive/.probe.XXXXXX)
    trap "rm -f \"$probe\" \"$probe.link\"" EXIT
    printf "predict archive probe\n" > "$probe"
    ln "$probe" "$probe.link"
    cmp "$probe" "$probe.link"
'
```

Install the updated `deploy/compose.yml` and `deploy/release.sh` under
`/srv/predict` using the existing administrator access. Create
`/srv/predict/archive.env` as a root-owned file readable by the restricted
deploy account. Begin with capture disabled while validating the mount. Use the
marker value from above.

```dotenv
PREDICT_ODDS_ARCHIVE_CAPTURE=0
PREDICT_ODDS_ARCHIVE_MOUNT=/srv/predict/odds-archive
PREDICT_ODDS_ARCHIVE_ID=REPLACE_WITH_REMOTE_MARKER
```

Deploy the owner-approved image containing migration 092 using the normal
release command. It backs up SQL before applying the additive migration.
The existing `collection-enabled` deployment marker and persisted operator
controls still govern acquisition. The archive is a separate Compose profile.
A configured archive starts after web and collector startup. Archive failure has
its own health check and logs.

From `/srv/predict`, use this wrapper for release-day checks.

```sh
predict() {
    docker compose --env-file ./archive.env --env-file ./current-images.env \
        --profile collection --profile archive "$@"
}
mountpoint -q /srv/predict/odds-archive
predict config --quiet
predict ps db web collector archive
predict exec -T archive python -m app.storage.odds_archive_export --check
predict exec -T archive python -m app.storage.odds_archive_export --status
```

Use the actual v1 exporter for the initial mounted-file check before authorizing
live staging. This provider-free probe uses a hidden test key and cleans it up
after the same file and directory fsync and read-back the worker uses.

```sh
predict exec -T archive python - <<'PY'
from pathlib import Path
import os
import tempfile
import gzip
from app.storage.odds_archive_export import DirectoryArchive, _sync_directory

archive = DirectoryArchive(os.environ['PREDICT_ODDS_ARCHIVE_ROOT'], os.environ['PREDICT_ODDS_ARCHIVE_ID'])
archive.verify_mount()
with tempfile.TemporaryDirectory(prefix='.probe-', dir=archive.path) as directory:
    root = Path(directory)
    source, target = root/'source', root/'published'
    raw = b'predict archive probe\n'
    with source.open('xb') as file:
        file.write(gzip.compress(raw, mtime=0))
        file.flush()
        os.fsync(file.fileno())
    os.link(source,target)
    _sync_directory(root)
    assert gzip.decompress(target.read_bytes()) == raw
    _sync_directory(archive.path)
PY
```

Set `PREDICT_ODDS_ARCHIVE_CAPTURE=1` in `archive.env` after the mount check
passes. Recreate the collector during the approved change window
with `predict up -d --no-deps --wait collector`. This uses normal source
reconnection and dispatch guards. The archive itself and its test commands
generate zero provider requests.

## Watch a busy slate

Before and during the approved idle-web test, take the following measurements
at 30-second intervals. Stop only web with `predict stop web`. Take enough
samples to cross an already scheduled poll and an archive flush. Restart web
with `predict up -d --no-deps --wait web`. Compare the first
`curl -fsS 'http://127.0.0.1:8784/api/comparison-current/updates'` result ID
and generation to the last complete sampled head, allowing for an intervening
collector publication. Verify Odds, Arb and EV separately and exercise filters
and Refresh against the same published cursor. Selected custom stake sizing
should use the leased pair only.

```sh
predict exec -T db psql -h /run/predict-postgres -p 55432 -U prediction_arb -d prediction_arb <<'SQL'
SELECT clock_timestamp(), runtime_id, heartbeat_at, global_stopped, paused_sources FROM data_runtime;
SELECT kind, id, generation, result_id, facts->>'published_at' AS published_at
FROM comparison_publication WHERE kind='live';
SELECT venue, max(received_at::timestamptz) AS native_receipt
FROM current_native_book GROUP BY venue ORDER BY venue;
SELECT max(to_timestamp(received_order)) AS sgo_quote_receipt FROM current_sgo_reference;
SELECT feed,staged,verified,verified_file_bytes,last_staged_at,last_verified_at,
       skipped,first_gap_at,last_gap_at,gap_reason FROM odds_archive_feed_status ORDER BY feed;
SELECT pg_database_size(current_database()) database_bytes;
SELECT sum(size) wal_directory_bytes FROM pg_ls_waldir();
SELECT wal_bytes wal_bytes_generated_since_reset FROM pg_stat_wal;
SQL
predict exec -T archive python -m app.storage.odds_archive_export --status
df -B1 /srv/predict /var/lib/docker /srv/predict/odds-archive
```

The owner may use the existing authorized fault controls and a scheduled or
fixture-only feed interruption to verify independent collection. Check the
isolated feed's source clocks, stale labels and dependent Arb/EV availability.
While an archive upload is pending, restarting only `archive` must reuse the
existing batch key. Testing a deliberate interrupt between read-back and SQL
acknowledgment is automated in the disposable PostgreSQL test lane. Preserve
explicit source pauses and provider account, reservation and hold records in
every drill.

The archive reports a separate unhealthy condition after 30 minutes of staged
lag or when the destination marker is inaccessible. Staging allows up to 64 MiB
of logical records. New staged bytes cannot exceed one third of SQL headroom after
reserving the greater of 192 MiB or the physical forecast for protected
checkpoints and an ordinary page. This reserve applies in both the shared
allocation and the combined database limit.
Board relations count toward the combined limit and use their own allocation.
The gap reason identifies which allowance ran out using `archive_staging_limit`,
`archive_shared_sql_headroom`, or `archive_combined_sql_headroom`. Older
`staging_or_disk_capacity` records do not identify the binding allowance. The
archive retains unacknowledged batches, records dropped counts and receipt bounds
when full, and lets live source admission continue. Normal
export starts when a group's oldest receipt reaches 15 minutes or its size
reaches the shard budget. Each file is scoped to the UTC receipt day and feed.
Late receipts for an exported day produce another immutable shard that replay
includes. Archive disk usage is the sum of verified shard lengths. WAL bytes
generated and present on disk are separate measurements.

For an incident, capture the feed's `first_gap_at`, `last_gap_at`, reason and
skipped count before any lifecycle change. `first_gap_at` and `last_gap_at`
bound all recorded missing source receipts for that feed. Recover only rows
whose original admitted evidence still exists in working SQL, a retained dump
or saved inspections. Reconcile exact identity, receipt clock and revision
before admitting a backfill. Maintain incomplete intervals as coverage gaps.
A killed exporter can leave dot-prefixed temp files. If needed, remove only
old dot-prefixed shard temporaries after stopping the exporter. Keep the marker
and every final shard.

To report a day's actual gzip bytes and record counts, run the following using
a UTC day that has passed the 15-minute export threshold. Include preceding
days when determining whether a top row is the first observation for its side.
Daily volume should cover continuously observed busy and quiet periods.

```sh
predict exec -T archive python -m app.storage.odds_archive_replay /archive --daily 2026-11-14
```

To verify a shard's content and reproduce an observed original Odds input, use
the exact event, quote identity and cutoff. This reads archived files only.

```sh
predict exec -T archive python -m app.storage.odds_archive_replay /archive \
    --feed kalshi --event EVENT_TICKER --identity '["MARKET_TICKER","OUTCOME_ID","asks"]' \
    --from-day 2026-11-14 --through-day 2026-11-14 --as-of 2026-11-14T22:00:00Z
```

For SGO, use a quoted JSON string containing the exact reference identity for
the bookmaker, event, odd ID and line. Replay verifies all selected shard and
row hashes. It returns the last observed price, size, availability, source and
receipt clocks, and the available definition and source binding. Use the live
application's existing exact evidence packets for historical custom-size
Arb, EV with specific fee evidence, or inspections requiring deeper ladders.
The v1 archive records admitted pregame material top changes, authentic
pregame native snapshot confirmations and the pregame members of successful
SGO pages. The receipt must precede the scheduled start, and source evidence
that play has begun excludes the observation. Separate source and runtime
health boundaries carry no event prices. An unchanged top can carry
one clock witness per 15-second native or five-minute SGO source bucket.
Intermediate currentness cannot be proved from these witnesses alone.
An omitted event or market gives no evidence that an offer closed.

## Rollback preserving collected evidence

The fastest rollback is functional. Set `PREDICT_ODDS_ARCHIVE_CAPTURE=0`
in `archive.env` and recreate only the collector with the wrapper above.
Existing stages can continue draining. If the mount is the fault, stop just
`archive` while investigating. Staging and published data remain in place.

For image rollback across 092, capture the currently running image digest
and current database/accounting backups before rerunning the app. The release
command enforces a forward migration ledger, so use the following exact manual
procedure with the confirmed previous 091 image. Migration 092 adds independent
archive tables. The 091 application still reads its existing schema on the
upgraded database. Stop archive while rolling back the app image. Keep the
shards, additive tables and modern image available to drain existing stages.
Do not overwrite the active database or accounting files with pre-upgrade
backups.

```sh
cd /srv/predict
rollback_image=REPLACE_WITH_CONFIRMED_091_IMAGE_DIGEST
docker compose --env-file ./archive.env --env-file ./current-images.env --profile archive stop archive
archive_image=$(sed -n 's/^PREDICT_ARCHIVE_IMAGE=//p' current-images.env)
PREDICT_WEB_IMAGE="$rollback_image" docker compose --env-file ./current-images.env \
    --profile collection up -d --no-deps --wait web
if test -f collection-enabled; then
    PREDICT_COLLECTOR_IMAGE="$rollback_image" docker compose --env-file ./current-images.env --profile collection \
        up -d --no-deps --wait collector
fi
printf 'PREDICT_WEB_IMAGE=%s\nPREDICT_COLLECTOR_IMAGE=%s\nPREDICT_ARCHIVE_IMAGE=%s\n' \
    "$rollback_image" "$rollback_image" "$archive_image" > current-images.env.tmp
mv current-images.env.tmp current-images.env
```

Verify the current root, leased/saved inspection evidence, current-row epoch,
operator controls, and account/hold state against the captured pre-rollback
values. Verify the retained staged backlog separately. Rehearse with the
previous tested image against a disposable restored database before the
hosted rollout.
