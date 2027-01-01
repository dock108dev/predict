# Predict on Contabo

Use `ssh contabo` from the Mac for the Contabo VPS. The separate `hetzner` SSH
alias still identifies the original server. Keep collection on one host only.
The GitHub environment and variable names below retain their original names
so the deployment keeps its branch protections and restricted SSH key.
At cutover, set the environment host and pinned host key together while
deployments are paused. Verify both against the new server before resuming.

From Dock108 Cloud, run `scripts/predict-cloud status` from the repository
root to check the release guard and receipt. Use `scripts/predict-cloud observe`
for a locked comparison of the receipt with the running installation after
adoption. Both commands are read-only. The restricted SSH username is
`predict-cloud`. The client uses `DOCK108_CONTABO_STATUS_URL` for the
Tailscale destination and the personal `PREDICT_CLOUD_SSH` binding for the
pinned host key and client identity. Keep the binding out of logs and Git.
`scripts/predict-cloud check-route` checks reachability only.

From a fresh Dock108 Desktop Cloud task, run
`~/.local/bin/predict-cloud preflight` for a private read-only comparison
before adoption. The installed client should match `scripts/predict-cloud`.
The host accepts only the literal operation, takes the deployment lock
without waiting and checks staging, service images, applied configuration,
the ordered migration ledger, recovery space, controls and unfinished work.
Keep the JSON private. A nonzero exit, incomplete report or unknown field
requires reconciliation. A complete sample is a point-in-time observation.
It cannot authorize a release, identify the installation from reused images,
or replace the receipt and Actions inventory check.

The optional `adopt-818` operation writes host state and requires separate
authorization. Never use it to diagnose a failed login. A status response
without a guard or receipt cannot establish the installed revision or schema.
Do not invoke a staged procedure unless the administrator verifies its expiry,
both exact guard hashes and the adoption interface against the approved version.

On this VPS, `/srv/predict-storage/odds-archive` is a local bind mount at
`/srv/predict/odds-archive`. Confirm the mount with `findmnt`, compare its
`.predict-archive-id` with `archive.env`, and verify `predict-r2-upload.timer`
and the last upload report. The local archive shares the system disk. R2
provides the separate off-host copy. The uploader uses Python 3.14 for
`compression.zstd` through the `50-runtime.conf` systemd drop-in. On Ubuntu
24.04 keep that runtime under `/opt/predict-python` when updating the host.
Check the effective command with `systemctl cat predict-r2-upload.service`.

Predict runs as `web`, `collector`, and `db` in a dedicated Docker Compose project.
The `archive` service exports odds history to a persistent destination with no TTL.
An off-host destination provides protection from loss of the application host.
See [archive deployment and verification](odds-archive-operations.md).
The [personal workspace](https://predict.dock108.dev/) requires the owner's
login for every page, API, asset and download. Caddy terminates TLS and checks
the public Origin. Its upstream is the permissioned Unix socket at
`/run/predict-owner-proxy/web.sock`. Web has no published TCP port.
Its container-only loopback listener serves the SQL health check.
PostgreSQL uses a separate private Unix socket.

### Prepare the owner proxy

Prepare the host once before releasing the managed Unix proxy. The commands
below assume the existing Debian Caddy service, Docker UID and GID 10001, and
the `/srv/predict` deployment root. Take root-only copies of
`/etc/caddy/Caddyfile`, the current Predict site, the previous Compose
manifest and any existing Caddy service drop-ins for recovery.

Create the dedicated credential directory. The existing username and bcrypt
hash can seed the first installation. Use the same private file for subsequent
password changes and replace the credential atomically.

```sh
sudo install -d -m 0700 -o 10001 -g 10001 /srv/predict/owner-auth
sudo install -m 0400 -o 10001 -g 10001 /etc/caddy/predict-auth /srv/predict/owner-auth/predict-auth
sudo tee /etc/tmpfiles.d/predict-owner-proxy.conf >/dev/null <<'CONF'
d /run/predict-owner-proxy 2750 10001 caddy -
d /run/predict-caddy-admin 0700 caddy caddy -
CONF
sudo systemd-tmpfiles --create /etc/tmpfiles.d/predict-owner-proxy.conf
```

The socket is created with mode `0660` in the setgid directory. Its owner is
web and its group is Caddy. The release checks these directory identities and
permissions before rollout and checks the actual socket as the Caddy user
before it switches the site. The mounted credential directory is read-only
and private to web. The credential and session tokens are excluded from logs.

In the existing global options block of `/etc/caddy/Caddyfile`, set
`admin unix//run/predict-caddy-admin/admin.sock`. Keep the current Predict
site imported during this step. If that site uses the original static
cookie snippet, first preserve it privately and replace the active snippet
with Basic authentication using the same existing credential:

```caddyfile
(predict_owner_session) {
    basicauth {
        import /etc/caddy/predict-auth
    }
}
```

Install this service drop-in as
`/etc/systemd/system/caddy.service.d/predict-admin.conf` so managed reloads
continue using the restricted admin endpoint:

```ini
[Service]
ExecReload=
ExecReload=/usr/bin/caddy reload --config /etc/caddy/Caddyfile --address unix//run/predict-caddy-admin/admin.sock --force
```

Validate the staged root configuration before replacing it. Reload systemd
and restart Caddy once to move the admin listener. Verify that signed-in
health works through the existing site, an anonymous request receives
`401`, the admin socket has the expected owner, and TCP port 2019 is closed.
Run `systemctl reload caddy` and repeat both HTTP checks. If the admin
transition fails, restore the backed-up root Caddyfile and service drop-in,
run `systemctl daemon-reload`, and restart Caddy with the protected prior
site. Retain Basic authentication during rollback.

The guarded release then installs the managed Unix proxy and Compose from its
verified image. Previous Compose and site retain their protected loopback path
during rollback. Caddy admin remains on the restricted Unix socket across
ordinary application rollbacks. If the previous image is being reinstated
after a password change, synchronize the private legacy bcrypt file first
so the previous site challenges for the current password.

### Remembered sessions

Sign in with the owner password on the HTTPS workspace. The browser carries
a Secure, HttpOnly, host-only cookie. The web process stores the hash of each
issued token with a 30-day server expiry in its private prepared volume.
Reloads and web replacements reuse active sessions from that volume.
The credentials and raw cookie are stripped before product handlers run.

The authenticated `GET /api/owner-session` returns session IDs, expiration
times and the current-session marker. Send a same-origin JSON POST to
`/api/owner-session/revoke` with the selected `id`. Sending an empty object
revokes the current cookie. A browser that supplies valid Basic credentials
can sign in again. Atomically replacing the private password file invalidates
the prior password epoch and all of its sessions as soon as web reads the
new file. Keep the legacy rollback password file synchronized privately.
For intentionally tunneled SSH access, forward to the permissioned Unix
socket and authenticate with the owner password:

```sh
ssh -N -L 127.0.0.1:8784:/run/predict-owner-proxy/web.sock contabo
```

A host still on the prior Compose and Caddy release uses the legacy tunnel
target `127.0.0.1:8784` on the remote side. Use the HTTPS workspace for
ordinary remembered sign-in.

For initial provisioning or recovery, an administrator installs the restricted
release script and the proxy once. Keep `/etc/caddy/Caddyfile` importing
`/etc/caddy/predict.Caddyfile`, and preserve `/etc/caddy/predict-auth`. For an
emergency proxy-only repair from the checkout:

```sh
scp deploy/predict.Caddyfile contabo:predict.Caddyfile
ssh contabo '
  set -eu
  sudo install -o root -g caddy -m 0640 predict.Caddyfile /etc/caddy/predict.Caddyfile
  sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
  sudo systemctl reload caddy
  rm predict.Caddyfile
'
```

After reloading, unauthenticated requests to the home page, research, APIs,
assets and favicon must return `401` with a `WWW-Authenticate` header. Foreign
browser origins remain refused. After signing in, normal routes and downloads
work through the permissioned proxy. Web strips the Authorization and Cookie
headers before entering product routes. Validate the site with the installed
Caddy binary. The protected legacy Caddy 2.6 site uses `basicauth`. The
managed site uses the app-owned session gate and the restricted admin socket.

```sh
curl -sS -D - -o /dev/null https://predict.dock108.dev/favicon.ico
curl -sS -D - -o /dev/null https://predict.dock108.dev/
curl -sS -D - -o /dev/null https://predict.dock108.dev/research
curl -sS -D - -o /dev/null https://predict.dock108.dev/admin
curl -sS -D - -o /dev/null https://predict.dock108.dev/my-bets
curl -sS -D - -o /dev/null https://predict.dock108.dev/api/bet-journal
```

## Checked staging maintenance

This procedure applies to the owner-authorized staging evaluation starting
from main `4303a277`. Only a trusted administrator selects a staging deployment.
The ordinary GitHub environment retains its main restriction. No token, SSH
key or password is passed to candidate jobs or copied from the Mac to the
application. Use the existing verified `contabo` SSH alias as root. Check that
no automatic release or maintenance is in flight. Leave explicit Stop, source
pauses, provider holds, execution controls and all studies untouched.

1. Independently review and pin the [launcher](../deploy/staging.py),
   [host handler](../deploy/staging-host.py), Compose, build recipe and CI
   files. Set `trusted` to the complete SHA of the reviewed tooling commit.
   Keep a private copy of only
   the trusted tools. Any change to the pinned inputs requires a new review.
   Use a clean private directory, never an unverified script from a build.
2. Set `candidate` to the exact checked staging tip and `incumbent` to the
   confirmed installed SHA. Select the successful staging and CodeQL push
   run IDs. Both must refer to that tip. Rerun the whole workflow after an
   infrastructure failure if components were retained across attempts.

```sh
: "${trusted:?Specify the independently reviewed tooling commit}"
tools=$(mktemp -d)
for file in staging.py staging-host.py image-inputs.py managed-config.py
do
    git show "$trusted:deploy/$file" > "$tools/$file" || exit 1
done
python3 -I "$tools/staging.py" install --trusted "$trusted"     --candidate "$candidate" --incumbent "$incumbent" --run "$run" --codeql "$codeql"
```

3. The default command verifies the candidate, main, installed ancestry,
   CodeQL jobs, published analyses and open findings, Full reports, focused
   comparison, artifact digests, role inputs and tree. The operator needs
   read access to code scanning results. A successful analysis can still
   report alerts. For staging, both checks require published results on the
   selected revision and no open CodeQL alerts on that branch. The public
   job ID locates the log and receipt. Only the live challenge under the
   host lock can authorize the handoff.
   Classic Docker may identify an image by its configuration digest.
   On this host the image ID is the OCI manifest digest. The launcher checks
   the exact tag in the digest-checked workflow archive, hashes its manifest and
   configuration, and verifies the platform, role, revision and inputs. Each
   role retains both digests. The installed container must match the manifest
   ID and the same labels. Add `--apply` to hand off once. This rechecks the evidence.
   The root handler takes the existing deploy lock, verifies all digests, schema,
   service roles and configuration, checks the proxy and binds a single-use
   15-minute challenge to the exact containers, request and images. The launcher
   checks the online branch tips and validation attempts while this lock is held.
   Pending commands, active studies, unresolved paid work and live execution
   prevent replacement. The incumbent stops before the successor can start.
4. The handler retains the verified main guard under
   `/srv/predict/staging-channel/main-release.sh` and atomically disables the
   automated handoff. Leave that refusal in place throughout staging, even
   across rollback. Main images remain pinned independently of the prior
   staging manifest. Automatic image cleanup is deferred during this interval.
   Check the existing backup timer and the next capture separately.
5. Check the receipt against actual running identities and
   `/srv/predict/staging-channel/active.json`. The private
   `/srv/predict/.staging-<nonce>/log` records stop/start milestones. If
   the launcher disconnects, inspect this log and `receipt.json` after the
   lock releases. Reconcile every role, runtime authority and provider
   reservations before retrying. Verify new usable receipts on each open
   game and signed-in Dashboard behavior separately.

To rehearse rollback set `incumbent` to the confirmed installed staging SHA
and use the current staging tip as `candidate`. The target is the separately
pinned main image set with its own Compose. No migration or dump restore runs.
If the older limits cannot safely accommodate the data, preserve the installed
compatible images and reconcile storage first.

```sh
python3 -I "$tools/staging.py" rollback --trusted "$trusted"     --candidate "$candidate" --incumbent "$incumbent" --apply
```

Repeat the checked installation against the verified main incumbent to return
to staging. Restore automatic main authority only after owner signoff and
promotion through the protected PR. Reconcile the checked main release and
staging data compatibility under the deploy lock before restoring the original
guard. The normal handler expects registry digests. Return to a verified
registry-backed compatible incumbent before using that handler. Never convert
a local staging tag to a registry digest by renaming it.

### Returning from checked staging to main

Use the reviewed tools above for the installed staging revision `7e9664c1`
after its promotion through #205. Select the current main tip and its main
CI and CodeQL push runs. For a merged PR, require validation of the exact
merged tree. For a direct push, require successful combined Full validation
and focused checks on the same revision and attempt, with a matching plan
in the prepared release.
Inspect the failed handoff log to confirm the staging refusal. Any other failure requires separate investigation.
Changes to the deployment contract, storage policy or migrations require
a new compatibility review. Verify backup and disk headroom first.

```sh
# The staging branch was merged and retired. Confirm the installed
# revision against the host manifest and running roles before promotion.
git fetch origin main
candidate=$(git rev-parse origin/main)
incumbent=7e9664c1c161357d639acd1451b908d2c8bfb876
python3 -I "$tools/staging.py" promote --trusted "$trusted" \
    --candidate "$candidate" --incumbent "$incumbent" --run "$run" --codeql "$codeql"
```

The command above only checks Git and GitHub. During approved maintenance,
after the study has stopped, use the host's authorized read-only package
access to run `docker pull` for each printed `images.<role>.tag` digest.
Keep credentials out of the request and logs. Verify the installed SHA,
then repeat the command with `--apply`. The host requires the real registry
digests, role labels and exact revision. It verifies the installed and
incoming schemas, checks ownership and storage under the deployment lock,
and keeps the running staging images available for rollback.

Before main can deploy again the replacement must pass startup, health,
owner and installed manifest checks. A failed replacement attempts to
restore the verified incumbent under the block. If the final guard write
or receipt fails, inspect the services, job log, `promoted.json`, installed
manifests and handler hash before retrying. Never remove the block by hand.
Check retained study history, pauses, new publications and the signed-in
Dashboard after handoff. An incumbent without drain support needs the
[one-time replacement permit](#collector-image-maintenance).

## Releases

An authorized push or merge to `main` can deploy automatically. [CI](CI.md)
checks the newest associated PR validation, including both parents and the
tested tree. A missing PR association or verified older base requires fresh
Full validation of the exact main revision with any additional SQL. A failed or
ambiguous associated PR blocks automatic release. Manual Full and Diagnostics
runs cannot supply that PR proof.

For an authorized recovery, select **Run workflow** on **CI**, choose `main`
and select one mode. The equivalent CLI is
`gh workflow run ci.yml --ref main -f mode=validate-only`. Substitute the
authorized mode from the table.

| Mode | What runs | Production effect |
| --- | --- | --- |
| `validate-only` (default) | Full validation with broad supplemental SQL and disposable proxy | No package write or SSH |
| `publish-only` | Same checks plus verified image publication | Registry writes only |
| `deploy` | Read installation, qualify delta and deliver outstanding eligible changes | Locked update or verified no-op |
| `maintenance` | Checked handoff for separately approved work | Can stop writers and replace the database within the protected transition |

Every dispatch checks current main. Use a new run after resolving a hold or
an expired proof. Never broaden an ordinary refusal into maintenance by
retrying. See the [decision table](CI.md#installation-decision).

Image builds overlap the proxy and remaining checks. Only after they pass
and current main is rechecked can the publisher write role input tags.
The installed digests can seed the builds. The publisher verifies each
candidate independently before it can reach the host.
Preparation includes setup and registry verification in the existing
110-second ordinary budget. Queue time, candidate validation and host rollout
are separate. If publication is `partial_or_unconfirmed`, inspect the per-role
registry history in the preparation artifact. Some writes may have committed.
Only a fully verified manifest can reach the SSH job. A superseded or disabled
handoff does not establish installation.

### Automatic migration eligibility

Keep automatic migration off until separately authorized. Review the exact
ordered SQL and corresponding grants, lock and runtime bounds, recovery
space, writer compatibility, representative volume rehearsal and isolated
restore. Restrict eligibility to bounded additive batches with no destructive
rewrite, data movement, privilege expansion or database image transition.
A constraint scan such as 173 needs measured headroom. Unreviewed changes
stay held. A successful fixture rehearsal grants no host authority.

A ledger digest is SHA-256 over each ordered filename, one space, the
lowercase SHA-256 of its SQL bytes and a newline. The permit key is SHA-256
of the prior and target ledger digests separated by one space and followed
by a newline. Derive both from reviewed inputs and compare the prior digest
with the locked observation. Set repository variable `PREDICT_MIGRATION_BATCH`
to the key. Under the host lock an administrator can create a root-owned
regular file `/srv/predict/automatic-migration` with mode 0600, containing
the key, one space, the approved ten-digit Unix expiry and a newline.
Use an expiry covering validation and backup. Revoke by removing the permit
under lock and clearing the variable. A changed ledger invalidates the key.

The host checks the prior installation, packaged history, approval and free
space on both filesystems. It requires more than twice the database size
free on each. It drains a configured collector, checks original control
state and settled work, stops writers and publishes a synced custom dump
only after a complete pg_restore decode. Migration backups use Zstandard
level 1 to shorten the pause. Use the pinned PostgreSQL 16 image or a
Zstandard-enabled PostgreSQL 16 client to restore them.
Recheck the permit and main tip before migration. For a drained collector,
recheck stopped ownership, controls and the paid ledger after backup and
before any restart, including recovery.
If those checks fail, keep writers stopped and reconcile the ledger, active
orders, source holds and staged publications. Verify zero pending migrations, role
access, configured services and owner progress before recording success.
A decode check is separate from restoring a rehearsal database in isolation.

After an interruption read the actual ledger and check ownership first.
Resume the old application only on its matching schema and safe controls.
After commit, repair forward with compatible code. Never replay a dump over
later decisions or reset provider reservations. For recovery compare a
separately restored cluster with all subsequent writes and reconcile retained
history and charges before any authorized switch. A stale receipt requires
administrator reconciliation under lock. Preserve it and the logs as evidence.

### Handoff recovery

Once SSH hands off a complete manifest, the host writes
`/srv/predict/last-release.log` and retains the deploy lock through health
verification and any rollback, including if SSH disconnects. Detailed logs
stay private. The `personal-beta-<run>-<attempt>` artifact contains
the [delivery readback](CI.md#release-readback) and, on handoff,
`release/metrics.json`. Match the SHA, run, attempt, mode and ordered role
digests in the `receipt` field. An installed receipt can coexist with
`maintenance_warnings`. Verify the next protected backup for `offsite_queue`,
check image retention for `image_cleanup`, and inspect the host log for
`other`.

If SSH disconnected, the receipt is missing or `handoff_uncertain` is true,
do not retry automatically. Wait for lock release and reconcile the host
log, running digests, `current-images.env`, service health and collector
identity. Check migration and backup state if applicable. A manifest from
another run or attempt cannot authorize SSH. If a fresh release is still
needed, use the approved mode on current main with fresh qualification.

The deploy job requires `HETZNER_DEPLOY_ENABLED=true` and a branch allowed by
the `hetzner` GitHub environment. Set `HETZNER_HOST` and the pinned `HETZNER_KNOWN_HOSTS`
entry as environment variables and `HETZNER_SSH_KEY` as an environment secret.
The key belongs to the restricted `predict-deploy` account. GitHub's job token
authenticates the GHCR pull and reads the GitHub `main` reference while the host
holds the deploy lock. The token is discarded after use.

Bootstrap `deploy/compose.yml` and `deploy/release.sh` in `/srv/predict` as root.
Keep this directory and the forced command root-owned. Subsequent managed files
come from the validated web-image bundle. The forced command validates the role
and build inputs of each Predict image digest. The host confirms the installed
SHA and exact checked digests after all configured roles pass health verification.

Web reads the existing state directory through a read-only mount. The collector
keeps its existing writable files, including the SportsGameOdds ledger, protected
originals, and staging. An image rollback can reuse the same paths. The separate
PostgreSQL role cutover below controls SQL privileges.

### Receipt recovery on existing split-role databases

Migration 167 gives the collector permission to reclaim empty receipt tables.
Use the guarded maintenance release above even if the permissions were already
repaired on the host. The grant is repeatable and the release records the
migration checksum. An ordinary fast release stops before rollout while this
migration is pending. For future permission changes, include an upgrade for
existing installations alongside the fresh-install policy. The release runner
only applies that policy when a migration is pending.

Check the three grants and the protected gap counter with a read-only query.

```sql
SELECT relname, has_table_privilege('predict_collector', oid, 'TRUNCATE') AS allowed
FROM pg_class WHERE relnamespace = 'public'::regnamespace
AND relname IN ('receipt_audit_native', 'receipt_audit_item', 'receipt_audit_use', 'receipt_audit_gap');
```

Expect true for the first three tables and false for `receipt_audit_gap`.
Let the collector handle retention and verify that new receipts link to
published revisions. A growing cumulative skip counter warrants investigation.

### Bootstrap the v2 release guard

The installed forced command drives the release before the incoming web
image can replace it. Check for `RELEASE_PROTOCOL_VERSION=2`,
`DATABASE_TRANSITION_VERSION=1`, `COLLECTION_CONTINUITY_VERSION=1` and
`COLLECTOR_DRAIN_VERSION=1`.
Compare the installed script hash with the checked revision.

The legacy v2 protocol is for pre-adoption recovery only. After adoption
only a checked handoff with the observed installation identity can write.
Never bootstrap across an active staging evaluation or unresolved handoff.
Verify the SHA-256 of both `deploy/release_state.py` and
`deploy/release.sh` against the same checked revision on the trusted checkout.
Transport both scripts and `deploy/bootstrap-release.sh` through the authorized
root administration path. Keep the installed copies and the deployment root
root-owned.

1. Pause the restricted deployment key and drain in-flight forced commands on
   the host before replacing any installed script. Retain the old script and
   record the active role digests while the command is paused.
2. Run `bash /path/to/bootstrap-release.sh /srv/predict /path/to/checked/release.sh CHECKED_SHA256`
   as root. It holds `deploy.lock`, verifies the staged script checksum and
   syntax and guard markers, and atomically replaces only the forced-command
   script. It refuses staging ownership or an existing receipt. Verify
   both `RELEASE_PROTOCOL_VERSION=2` and `DATABASE_TRANSITION_VERSION=1` in
   `/srv/predict/release.sh`.
3. With the key still paused, install the checked `release_state.py` in
   `/srv/predict` as root. Verify its hash. Independently reconcile the
   installed commit, immutable image digests and build inputs using the
   original release checkout, historical receipts, running roles, applied
   configuration and actual ordered schema. Reuse can leave older build
   revisions. Do not guess the installed commit from a tag or green run.
4. With the key paused, run the read-only administrator command
   `flock -x deploy.lock python3 -I release_state.py inspect VERIFIED_INSTALLED_SHA`
   in that directory. The revision is your input. Compare the returned state
   with the independent evidence above, including the database pin, cluster,
   enabled services, ownership and exact migration checksums. Keep the result
   private. Only after an exact match and separate authorization, use the
   reviewed `expected` digest as the last argument to
   `flock -x deploy.lock python3 -I release_state.py adopt VERIFIED_INSTALLED_SHA EXPECTED_DIGEST`.
   Adoption reads the state again and refuses drift, staging or an existing
   record. Run `flock -x deploy.lock python3 -I release_state.py observe`
   and compare the state with the inspection. On an interrupted reply, read
   back first. Preserve conflicting records and keep delivery paused. Never
   delete a receipt to clear a refusal.
5. Restore the key only after verification. Start with validation, then
   an approved ordinary deploy on current main. Check role and cluster
   continuity, Stop, holds, paid work, signed-in reads and fresh eligible
   observations. Repeat the comparison to verify a no-op. Keep automatic
   migration disabled until an approved window. Disable further delivery
   with `HETZNER_DEPLOY_ENABLED=false` and let active work finish before
   any rollback. A guard update needs the same supervised reconciliation.

Normal role rollback preserves the bootstrapped guard. If a manual host restore
reinstates a v1 script, the freshness guard is absent. Pause the restricted key,
drain old commands, and retry the same verified bootstrap before another v2
handoff. Keep the old script as recovery evidence and leave v1 handoffs paused.
After migration 152 commits, the earlier images cannot reopen that schema.
Recover the pre-migration cutover by restoring its verified backup and
reconciling acquisition and accounting state before restarting earlier roles.

Web owns the `predict_prepared` volume for derived Market history.
A read-only preparation worker publishes complete versions and records
build time, output size and failures. Web restarts can serve the last good
version. Paper Trading reads its own consistent PostgreSQL snapshot.
Private owner state and PostgreSQL use their existing mounts.

An authorized schema maintenance run flushes its completed pre-migration dump
and publishes it atomically. The uploader keeps the two newest usable local
migration dumps for rollback and reclaims older copies after R2 verification.
Preserve unpublished and questionable legacy dumps for investigation. To restore
from loss of the server, follow the off-host checksum and disposable restore
steps, then reconcile the separate acquisition
and accounting state before resuming dispatch. [Off-host restore](odds-archive-operations.md#off-host-restore)

For the migration from 140 to 141, preserve the retired SGO valuation queue
before dispatching schema maintenance. Run [the offline export](../scripts/export_retired_sgo_queue.sql)
through `psql -XqAt -v ON_ERROR_STOP=1` on the existing project socket. Save
stdout as CSV and stderr as the source manifest in private evidence storage.
Record the file SHA-256. In a disposable database migrated through 140, use
`\copy public.native_trading_sgo_work FROM 'queue.csv' WITH (FORMAT CSV, HEADER MATCH)`
and rerun the export to verify the row count and source digest. The guarded
pre-migration custom dump also contains the table. Recover it before reopening
the prior revision by restoring that dump into a disposable PostgreSQL 16
database and checking the same count and digest. Migration 141 removes the
retired table and its local indexes. The occurrence index on `native_trading_offer`
and the delivery evidence in `native_trading_snapshot` remain in use.

For the personal Monitor/Live deployment, install and run the committed
`deploy/configure-retention.sh` as root before dispatching the image release.
It creates a persistent host archive and `archive.env` only if no archive
configuration exists, preserving an owner's existing destination. The next
authorized maintenance release applies that configuration to collector and archive. This
initial destination has no off-host backup; provision additional capacity and
an external backup for indefinite growth. Never delete verified history as a
routine disk cleanup. See [Monitor/Live behavior](monitor-live.md).

Web, collector, and archive share Docker layers and have separate image
references. A release preserves a running service's image when its build inputs
match. Dashboard assets and dedicated web entry points roll only web. If a
Compose change affects only the expanded web definition, the host verifies
PostgreSQL with `--no-recreate` and keeps the collector out of both rollout
and rollback. When reusing an enabled collector, the release checks
the same single running container, image ID and start time before and after rollout.

### Automatic collector image updates

After the first drain-capable collector is installed, a checked fast release
can replace the collector for an image change with the same schema, database,
Compose, Caddy site, release handler and archive and database role settings.
The current owner must be healthy and dispatching. Stop, pending commands,
active execution, unknown ownership or an existing maintenance decision
prevent automatic replacement. An invalid permit always blocks the release.

1. Keep collection running while updating web and archive. Recheck main,
   the incumbent, configuration and health. At `PREDICT_COLLECTOR_DRAIN_STARTED`
   the incumbent fences new paper
   admissions, waits for earlier transactions, checks and decisions, and
   takes the shared paid-request lock after in-flight work finishes. The
   drain budget is 30 seconds. A private 60-second lease expires if the
   runner disappears. No durable Stop, pause, experiment or hold is cleared.
2. Recheck main, owner and controls, commands, execution, proxy and the
   provider ledger. Unsettled reservations and staged publications block
   shutdown. Cancel a refused drain and roll back affected web/archive images.
3. At `PREDICT_COLLECTOR_MAINTENANCE_STARTED` signal the exact container,
   allow 120 seconds for shutdown and require exit 0, stopped status and
   zero owners. Start the replacement with the Compose 180-second health
   timeout. Allow another 60 seconds for a new runtime, a single lock owner,
   retained config and pauses, dispatch, heartbeat and drain support.
   If a Dashboard feed was receiving in the preceding minute, require a
   fresh Dashboard receipt after startup. Verify individual venues and
   sportsbook eligibility separately. Quiet periods can pass without a receipt.
4. An unverified shutdown stops automatic collector recovery. Only affected
   web and archive images can roll back. Reconcile exit status, ownership,
   Stop, holds, pending work and paid accounting before authorizing a restart.
   If startup fails, drain a running candidate before rollback. If no candidate
   is running, verify the original stopped owner, controls and settled work
   again. Check the final receipt against a fresh locked observation.
   The measured interval in `last-release.log` starts at the container stop
   and ends at verified ownership. Include the earlier drain and any rollback
   when checking source clocks for the full coverage gap.

### Collector image maintenance

**First rollout from a collector without drain support.** Prepare the permit
below only after the [supervised guard bootstrap](#bootstrap-the-v2-release-guard).
A legacy collector cannot fence new work, so an unpermitted
first handoff refuses before service rollout. No hotfix commit is needed.
Use the checked main release with the same schema, database, role settings,
archive settings, Compose and Caddy site. The installed handler must match
the candidate before handoff. A root operator can authorize one
replacement during an approved window. Never automate permission on push.

1. Verify the approved main SHA and the deployed collector digest, health,
   runtime start and ownership. Check current source schedules, pending
   paper work, active paid requests, holds and Stop. Wait for protected work
   to finish. Record the original controls and last usable source clocks.
2. Under the host deploy lock, create a new root-only mode 0600 file
   `/srv/predict/collector-replacement.once` without overwriting an earlier
   one. Its first line is the full approved main SHA. Its second line is
   the exact output of `collector_identity` against the installed manifest
   (container ID, image ID, running state and Docker start timestamp).
   Terminate both lines with a newline. The file expires after 15 minutes.
3. Release the lock. The checked handoff verifies the binding twice,
   waits for the other services, rechecks main and probes the proxy.
   Pending verification, execution, commands or held provider work prevent
   replacement. These final reads cannot exclude a new request arriving
   before shutdown. Reconcile all attempts and reservations afterward.
   The host consumes the file before replacing the collector. If refused,
   reconcile the release log and remove any unused permit under the lock.
   Never repeat an uncertain handoff. Startup failure invokes rollback
   in the same maintenance window.
4. Verify one owner, image IDs, controls and account totals. Check fresh
   native and sportsbook receipts and eligibility on both venues. Report
   the full loss of coverage including recovery, even after rollback.
   Never label a pre-restart publication as new.

### Database image maintenance

Before replacing the database image, verify free space for a recovery dump,
check [disposable image qualification](CI.md#image-qualification), and schedule
writer downtime outside protected captures. The handler checks the previous
image and cluster, pulls the pinned PostgreSQL 16 replacement, stops web and
the writers, and validates and publishes a custom-format dump before switching.
This applies even when the migration count is zero. Compare the final
`PREDICT_DATABASE_VERIFIED` entry in the host log with the expected Compose
pin and running Docker ID, alongside the successful application receipt.

On failure the handler attempts to reopen the previous database image on
the same volume. It checks the cluster identity, previous schema compatibility
and applicable role access before resuming previously running services. If
recovery is unverified, keep writers stopped and inspect the log and volume.
Preserve later receipts, decisions, grades, quota, holds, Stop and pause state.
Restore a verified backup on separate storage when needed and reconcile later
writes before cutover. Never overwrite the active volume with a stale dump.

The release script records the active references in `current-images.env` and the
prior references in `previous-images.env`. The first release reads the old
`current-image` file to recover the previous image. Schedule changes to
`archive.env` with collector and archive maintenance.

After a healthy release records its current and previous references, the managed
cleanup removes only obsolete Predict images. It protects every running or stopped
container image and both release reference sets, refuses cleanup when rollback
identity cannot be resolved, and never forces image removal. A maintenance refusal
is reported separately from release health. No volume, database, archive or backup
is removed by image maintenance.

### Guarded PostgreSQL role cutover

Schedule this maintenance only after the owner explicitly authorizes the hosted
cutover and a disposable PostgreSQL 16 copy at the installed migration level
passes the [role qualification](postgresql-roles.md). Use the validated installed
revision and keep its image digests fixed throughout the role-only change. Keep
the Win $25 campaign, original receipts, paper decisions and grades, accounting,
and spool on their existing mounts. Keep the existing activation files, Stop
and source pauses, and select a window outside protected captures.

Run from `/srv/predict` as root in Bash. Keep the parent maintenance shell open
with file descriptor 9 locked while running the command blocks. Save the exact
running image digests and OCI revisions, the active service list, migration
ledger, Stop/pause choices and account/quota/hold evidence privately. Stage the
two tracked socket-auth files from the qualified checkout in a private operator
directory. Hold `deploy.lock`
through the maintenance, including smoke checks or recovery. The GitHub release
script acquires the same lock, so run the commands below against the installed
images and dispatch any later release after closing this maintenance session.

```bash
umask 077
cd /srv/predict
exec 9>deploy.lock
flock -x 9
[[ ! -e postgres-roles.env && ! -L postgres-roles.env ]]

base=(docker compose --env-file current-images.env)
if [[ -f archive.env ]]; then base+=(--env-file archive.env); fi
profiles=(-f compose.yml --profile collection --profile archive)
legacy=("${base[@]}" "${profiles[@]}")
psql_in_db=("${legacy[@]}" exec -T db psql -X -v ON_ERROR_STOP=1
            -h /run/predict-postgres -p 55432 -U prediction_arb -d prediction_arb)
bootstrap=("${legacy[@]}" run --rm --no-deps -T --user 0:0
           -e PREDICT_DB_ROLE=prediction_arb web python -m app.storage)
recovery=$(mktemp -d "$PWD/.role-recovery.XXXXXXXX")
cp current-images.env "$recovery/"
running=$("${legacy[@]}" ps --status running --services web collector archive)
[[ -n $running ]]
mapfile -t active <<< "$running"
printf '%s\n' "${active[@]}" > "$recovery/active-services"
```

Proceed after every setup command succeeds. Keep the lock in the parent shell
if a maintenance block ends early. Use the existing collector disk reserve as
the floor when selecting the backup destination. If a local export could fall
below that floor, stream the same `pg_dump` output over the operator's SSH
session to a private location with sufficient headroom.

```bash
(
set -euo pipefail
"${legacy[@]}" cp web:/predict/deploy/managed/managed-config.py "$recovery/managed-config.py"
[[ $("${bootstrap[@]}" migration-status) == 0 ]]

"${legacy[@]}" stop "${active[@]}"
"${psql_in_db[@]}" -Atqc 'SELECT version, sha256 FROM public.schema_migration ORDER BY version' \
    > "$recovery/migration-ledger"
"${legacy[@]}" exec -T db pg_dump -h /run/predict-postgres -p 55432 \
    -U prediction_arb -d prediction_arb -Fc -Z1 > "$recovery/database.dump"
"${legacy[@]}" exec -T db pg_restore --list < "$recovery/database.dump" > "$recovery/database.contents"
"${legacy[@]}" exec -T db stat -c '%a:%u:%g %n' /var/lib/postgresql/data/pg_{hba,ident}.conf \
    > "$recovery/socket-auth-modes"
"${legacy[@]}" cp db:/var/lib/postgresql/data/pg_hba.conf "$recovery/pg_hba.conf"
"${legacy[@]}" cp db:/var/lib/postgresql/data/pg_ident.conf "$recovery/pg_ident.conf"
python3 - "$recovery" <<'PY'
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

spool = Path('state/predict-current/experiment-depth-stage.sqlite3')
if spool.exists():
    target = Path(sys.argv[1]) / spool.name
    with closing(sqlite3.connect(f'{spool.resolve().as_uri()}?mode=ro', uri=True)) as source:
        with closing(sqlite3.connect(target)) as copy:
            source.backup(copy)
            assert copy.execute('PRAGMA quick_check').fetchall() == [('ok',)]
PY
)
```

Follow the [off-host restore workflow](odds-archive-operations.md#off-host-restore)
to load the dump into disposable PostgreSQL 16 and compare its migration ledger
and protected-record snapshot before changing ownership. The restore uses
`session_replication_role=replica` for the load so runtime triggers do not
process restored rows as new writes. Ensure the hosted bootstrap has installed
`pgstattuple` for guarded physical maintenance, then use the role-capable
image to apply the split ownership and grants.

```bash
"${psql_in_db[@]}" -qc 'CREATE EXTENSION IF NOT EXISTS pgstattuple'
"${bootstrap[@]}" roles-enable
```

Use the [provisioning instructions](postgresql-roles.md#authorized-transition)
for the four distinct SCRAM passwords, private files and exact `postgres-roles.env`
contents. While the legacy authentication files are still active, set the role
passwords using `psql`'s interactive `\password` prompt. Keep a trusted database
container console available. Install the qualified HBA and identity map in the
existing data directory, owned by the database container's `postgres` user.
Before reloading, check that both `pg_hba_file_rules` and
`pg_ident_file_mappings` report zero errors. After reloading, verify a fresh
bootstrap connection through `psql_in_db`. Use the following commands once the
private `postgres-roles.env` is in place.

```bash
split=("${base[@]}" --env-file postgres-roles.env "${profiles[@]}")
(
set -euo pipefail
"${split[@]}" config --format json > "$recovery/split-compose.json"
[[ $(python3 -I "$recovery/managed-config.py" database-profile "$recovery/split-compose.json" "$PWD") == split ]]
for service in web collector archive; do
    [[ $service != archive || -f archive.env ]] || continue
    "${split[@]}" run --rm --no-deps -T "$service" python -m app.storage verify-role
done
[[ $("${split[@]}" run --rm --no-deps -T \
    -e PREDICT_DB_ROLE=predict_migrator \
    -e PREDICT_DB_PASSWORD_FILE=/run/predict-migrator \
    --volume "$PWD/postgres-migrator:/run/predict-migrator:ro" \
    web python -m app.storage migration-status) == 0 ]]
"${split[@]}" up -d --no-deps --force-recreate --wait --wait-timeout 180 "${active[@]}"
)
```

Query `session_user`, `current_user` and `rolsuper` using the application's
actual connection in each running service and in the one-off migration
container. Verify the designated `predict_*` login, absence of superuser,
migrator ownership of the application objects and no write privilege for web on
the protected accounting, source evidence, receipt tables, decisions or grades.
Compare the saved migration ledger and control settings. Use authenticated
Markets and open quote reads, a Novig stream reconnect, a Data history read and
export, Paper Trading history and exact evidence in Support. Verify an authorized
collection command and collector acknowledgment while preserving Stop and
source pauses. Check the next normally scheduled collector receipt, archive
acknowledgment and any already-authorized paper decision through their original IDs and clocks.

**Recovery in the same maintenance window.** If the split startup or smoke
checks fail, stop the members of `active` with the split Compose inputs. If
`roles-enable` committed, run `"${bootstrap[@]}" roles-rollback` while the
trusted UID 0 socket login and role-capable image are available. Restore the
saved `pg_hba.conf` and `pg_ident.conf` into the current volume with their original
ownership and modes, reload PostgreSQL, and verify a fresh legacy bootstrap
connection. If the new socket rules broke bootstrap, first restore the auth files
and use `pg_ctl reload` as the database container's OS `postgres` user. Move the
private `postgres-roles.env` into the private recovery directory. Recreate only
the previously active app services and repeat the migration, controls,
protected-data and signed-in health checks.

```bash
"${legacy[@]}" up -d --no-deps --force-recreate --wait --wait-timeout 180 "${active[@]}"
```

Keep the original volumes, current spool and captured backups. Role rollback
changes ownership and grants. Restoring an earlier data snapshot would discard evidence
committed during the window. The release script's image rollback alone leaves
host-managed socket authentication and credentials in place.

### Collector recovery after the Win $25 receipt expansion

Migration 129 raises the Win $25 receipt limit from 512 KiB to 8 MiB. The
previous collector can only drain the legacy SQLite table. It also requires the
exact migration file to start against the upgraded PostgreSQL ledger. Recover
the collector independently of web and archive. Keep the current PostgreSQL
volume and schema so the campaign, saved runs, and receipts committed since the
migration remain available.

From `/srv/predict`, use the installed Compose file and the same optional
`archive.env` and `postgres-roles.env` files as the normal release. In Bash,
initialize these commands under the host release lock. For a successful
rollout, use the collector digests from `current-images.env` and
`previous-images.env`. If rollout failed after migration, use the attempted
candidate digest from that release and the pre-rollout digest from the retained
release record. Image manifests are recorded only after health checks pass.

```bash
exec 9>deploy.lock
flock -x 9
compose=(docker compose --env-file current-images.env)
for file in archive.env postgres-roles.env; do
    if [[ -f $file ]]; then compose+=(--env-file "$file"); fi
done
compose+=(-f compose.yml --profile collection --profile archive)
candidate_collector=$(sed -n 's/^PREDICT_COLLECTOR_IMAGE=//p' current-images.env)
previous_collector=$(sed -n 's/^PREDICT_COLLECTOR_IMAGE=//p' previous-images.env)
[[ $candidate_collector =~ ^ghcr\.io/dock108dev/predict@sha256:[a-f0-9]{64}$ ]]
[[ $previous_collector =~ ^ghcr\.io/dock108dev/predict@sha256:[a-f0-9]{64}$ ]]
```

1. Stop `collector`. Using the installed candidate image, take a consistent
   copy of its exact spool and run the spool initialization below. It moves
   already-accepted larger rows and their associated decision or follow-up out
   of the previous collector's `staged` table in one SQLite transaction.
   Proceed after the command succeeds. Preserve the backup alongside the
   spool.

   ```bash
   "${compose[@]}" stop collector
   PREDICT_COLLECTOR_IMAGE="$candidate_collector" "${compose[@]}" \
       run --rm --no-deps -T collector python - <<'PY'
   from contextlib import closing
   from pathlib import Path
   import sqlite3
   from tempfile import NamedTemporaryFile

   from app.collection.current_storage_policy import require_disk_space
   from app.collection.experiment_depth_stage import DepthStage

   path = Path('/predict/.local/predict-current/experiment-depth-stage.sqlite3')
   if path.exists():
       require_disk_space(path, 3 * path.stat().st_size + 128 * 1024)
       with NamedTemporaryFile(prefix='experiment-depth-before-rollback-',
                              suffix='.sqlite3', dir=path.parent, delete=False) as copy:
           with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(copy.name)) as backup:
               source.backup(backup)
           print('Retained spool copy:', copy.name)
   DepthStage(path).initialize()
   with closing(sqlite3.connect(path)) as spool:
       legacy = spool.execute('SELECT count(*) FROM staged').fetchone()[0]
       parked = spool.execute('SELECT count(*) FROM staged_large').fetchone()[0]
   print('Legacy receipts:', legacy, 'Parked receipts:', parked)
   PY
   ```

2. Copy the byte-identical `129_experiment_depth_receipt_capacity.sql` from
   the installed candidate image to a private host directory. Use a temporary
   Compose override for the collector only. Set `image` to the verified
   previous collector digest and bind the copied file read-only at
   `/predict/app/storage/migrations/129_experiment_depth_receipt_capacity.sql`.
   Keep the normal `./state` mount.

   ```bash
   recovery_dir=$(mktemp -d "$PWD/.collector-recovery.XXXXXXXX")
   override="$recovery_dir/compose.yml"
   receipt_migration="$recovery_dir/129_experiment_depth_receipt_capacity.sql"
   container=$(docker create --network none --entrypoint /bin/true "$candidate_collector")
   docker cp "$container:/predict/app/storage/migrations/129_experiment_depth_receipt_capacity.sql" \
       "$receipt_migration"
   docker rm "$container"
   chmod 0644 "$receipt_migration"
   cat > "$override" <<EOF
   services:
     collector:
       image: $previous_collector
       volumes:
         - type: bind
           source: $receipt_migration
           target: /predict/app/storage/migrations/129_experiment_depth_receipt_capacity.sql
           read_only: true
           bind:
             create_host_path: false
   EOF
   fallback=("${compose[@]}" -f "$override")
   status=$("${fallback[@]}" run --rm --no-deps -T collector python -m app.storage migration-status)
   [[ $status == 0 ]]
   ```

   Start the fallback with `"${fallback[@]}" up -d --no-deps --wait collector`
   after `migration-status` prints `0`, if the collector was running before
   recovery. The previous collector can drain its original-sized entries. The
   parked receipts keep their hashes, clocks, and follow-up links. A write guard
   preserves the parked occurrence if the previous collector tries to recapture it.

3. To return to the candidate, run `"${fallback[@]}" stop collector`. If
   collection should be running, use the main Compose file to recreate the
   candidate with the same state mount.

   ```bash
   PREDICT_COLLECTOR_IMAGE="$candidate_collector" "${compose[@]}" \
       up -d --no-deps --force-recreate --wait collector
   ```

   The candidate drains both tables and resolves already committed entries
   against their original IDs. Review dispositions for the parked receipts.
   Keep the backup as recovery evidence. Reusing it as the active spool would
   discard any intervening staging and disposition changes.

Create a private `postgres-bootstrap` file with a random password for a new
cluster. The database uses a shared Unix socket and a persistent `predict_postgres`
volume. The staging Compose profile gives web and collector a shared 16 GiB SQL
allowance plus 8 GiB for Dashboard tables, including 4 GiB of logical snapshots.
The pinned rollback profile uses 4.75 GiB, 512 MiB and 384 MiB respectively. PostgreSQL
reclamation still starts at about 1.2 GiB, leaving room for rewrites under load.
The 1 GiB free-disk floor and logical retention limits still apply. Source
credentials live in `/srv/predict/provider-secrets` as mode 0600
files owned by UID 10001. The collector alone mounts them. Use `kalshi.json`
and `polymarket_us.json` with the fields in
[Credentials](configuration.md#credentials), and put the SportsGameOdds key on
one line in `sportsgameodds`. Set `direct_novig_enabled` to `false` in the server's
source configuration to get Novig prices through SportsGameOdds. The legacy Odds API's existing account records are
retained. Its macOS-bound credential verification needs separate requalification
before selecting that provider on the server.

## Using the personal server from the Mac

Open `https://predict.dock108.dev` and sign in with the existing owner credentials.
On the Unix-proxy release, web remembers a successful login for 30 days,
including browser restarts and normal server deployments. Clearing or
revoking a session, expiry, or a separate private-browsing session requires
another login.
Hosted use requires no local `.env` change, running local app, SSH tunnel or
provider API key. Collection, research checkpoints and exports run on the server
without the browser open.

The existing GitHub deployment settings are already configured:
`HETZNER_DEPLOY_ENABLED` is a repository variable; `HETZNER_HOST` and
`HETZNER_KNOWN_HOSTS` are `hetzner` environment variables;
`HETZNER_SSH_KEY` is that environment's restricted-key secret. Provider API keys
stay in `/srv/predict/provider-secrets`, mounted only into collector. Do not put
provider keys or a personal access token in GitHub for this deployment.

The Mac's private `.env` is for optional local acquisition, not hosted operation.
Leave it private and out of Git. While this server owns acquisition, keep
`.local/predict-remote-collection-owner` present: it prevents accidentally starting
a second local collector. Read-only [snapshot development](local-ui-development.md)
continues to work with the `contabo` SSH alias and PostgreSQL tools.
Do not remove the marker to resolve a local startup error; acquisition ownership
requires transferring the latest state and accounting deliberately.

The one-time server cleanup keeps older migration backups and the retired
application's data in a private off-host archive on the Mac. These copies and the
live odds archive are different records. Preserve the Mac archive alongside
the automated encrypted R2 backups and verified archive shards.
[Off-host operations](odds-archive-operations.md)

The off-site report can record a deferred database backup alongside successfully
uploaded odds shards. Read `database.deferred` for the cause and the verified
backup date for recovery-point age. Insufficient dump headroom requires freeing
verified redundant space or providing a staging volume above the measured dump
requirement. Confirm a new encrypted object and perform a disposable restore
before retiring retained recovery copies.

## Current-row cutover

The current-row release applies forward migrations for per-offer calculations
and coalesced recovery work, then drops generated amount-specific board tables.
The release workflow takes its normal pre-migration database backup. A rollback
must account for these schema changes: an earlier image expecting the dropped
generated tables is not schema-compatible. Preserve subsequent acquisition and
accounting when recovering; do not restore old protected records over new ones.

Caddy forwards every public route through the permissioned socket and web's
owner-session gate, including `/api/pregame`, `/api/pregame/updates` and
`/api/health`. The separate health listener is available only inside the
container. Verify the exact installed image revision, a normal source receipt
through current-row commit, and authenticated browser display.

## Collection ownership and recovery

Restore a logical PostgreSQL backup into the new database while collection is
disabled. Copy the current source configuration and the separate accounting
state with both collectors quiescent. Preserve `.local/predict-odds`, the account
and window files, any alternate authority file, and the native attempt records.
Check the restored `data_runtime` Stop and pause state and compare the ledger
checksums before enabling collection. Keep `/srv/predict/state` private and
writable by UID 10001. Keep `.local/predict-remote-collection-owner` on the Mac
once the server owns collection. To move ownership back, quiesce the server and
transfer the **latest** database and ledgers before removing that marker.

Create `/srv/predict/collection-enabled` once the server owns collection. The
release script then starts the collector as a persistent Compose service. It
collects and calculates affected-game current rows with no browser running, subject
to existing schedules and budget guards. Collector health uses bounded owner
heartbeat/dispatch/failure checks and distinguishes deliberate Stop or disabled
collection. Web health calls `/api/health`, which checks current SQL read availability
without importing or invoking financial arithmetic. Neither health check proves
a real offer reached the browser. See [current pregame](current-pregame.md).
Check the collector logs for startup, dispatch or publication errors.
Admin Stop and source pauses stay in PostgreSQL and survive service or host
restarts. The release script checks the
applied migration digests, backs up PostgreSQL before forward migrations, and
restores the previous image after a failed health check when the schema is
unchanged. For a failed release that did migrate, inspect the retained backup
and the current data before choosing a recovery. Keep any subsequent provider
accounting intact. Back up PostgreSQL and the accounting files off the server.

## Observing a live slate

The collector records each appearance of an exact cross-venue pair with
positive modeled after-fee return at the desk's default $100 stake before fees.
The record captures the first qualifying publication's two prices, selections,
source clocks, total funding, lowest modeled net payout and profit, and the
states modeled. It also records when the captured depth does not support the
allocation. The completed-game model alone does not qualify full arbitrage.
A pair opens another entry if a later
publication drops it and it subsequently qualifies again. Closed entries are
retained for up to 30 days, with a limit of 10,000. From `/srv/predict`, read
the latest entries with an administrator connection.

```sh
docker compose --env-file ./current-images.env exec -T db \
  psql -h /run/predict-postgres -p 55432 -U prediction_arb -d prediction_arb -x \
  -c 'SELECT appeared_at, disappeared_at, pair_id, generation, facts FROM arb_appearance ORDER BY appeared_at DESC, id DESC LIMIT 25'
```

Run the coverage sampler in `web` and save its JSON lines outside the container.
For example, from `/srv/predict`:

```sh
docker compose --env-file ./current-images.env exec -T web \
  python scripts/live_coverage_census.py --phase live --samples 240 > live-coverage.jsonl
docker compose --env-file ./current-images.env exec -T web \
  python scripts/pipeline_storage_report.py /tmp/storage.json
docker compose --env-file ./current-images.env cp web:/tmp/storage.json ./storage.json
```

Take storage and account snapshots before and after the window. Compare the
fresh source, matched, and published counts by sport and market against the
scheduled games. Record worker outages, missing quote coverage, accounting deltas,
database growth and resource pressure alongside coverage.

For the active after-fee campaign, the HTTP confirmation cutoff in the capture
log is receipt evidence. A Novig book can support a modeled trade after five
seconds while it remains the latest admitted pregame offer. Check the exact
revision, venue lifecycle, sporting state, and current sportsbook reference
before diagnosing a missed decision. The experiment's pregame deadline is
kickoff or the earlier supported market boundary. Compare the decision timestamp
to that boundary and use the recorded window assessment for a pass. A missing
assessment on an older pass leaves the stage unobserved. [Pregame price contract](data-app-runtime-contract.md#pregame-prices-and-calculations)
