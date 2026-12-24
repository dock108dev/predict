# Local storage preview

Run from the checkout with the local Python environment and `lsof`.
Keep the result private. It contains paths, times and metadata hashes.

```sh
umask 077
mkdir -p .local
report=$(mktemp .local/inventory.XXXXXXXX)
.venv/bin/python -B -m scripts.storage_preview > "$report" &&
  .venv/bin/python -c 'import json,sys
r=json.load(open(sys.argv[1]))
print(r["available_bytes"], r["candidate_upper_bytes"], r["reclaimed"])' "$report"
```

Read the three values as available filesystem bytes, the upper bound on
candidate blocks and bytes reclaimed. The command never removes anything.
An interrupted run, invalid JSON or nonzero exit gives no decision.
[Implementation](../scripts/storage_preview.py) · [Disposable tests](../tests/test_storage_preview.py)

## Interpreting the inventory

The fixed scope covers direct children of `.local`, the local environment and
configuration file, build output, test reports and test and lint caches. It
excludes Git objects, source files, Docker storage and external volumes.
Apparent size sums file lengths and directory entries. Allocated size counts
512-byte blocks once per device and inode, attributing hard links to their
first path. Sparse files, compression, snapshots and shared copy-on-write
blocks can make actual savings smaller. Guaranteed reclamation is zero.
Modification times are the latest observed writes. They cannot establish
last read or inactivity. Open files are a snapshot for the current user only.

| Material | Default | Before considering anything else |
| --- | --- | --- |
| Private settings, ledgers, quota, holds, Stop records and experiment history | Protect | Keep the authoritative store and all unresolved exposure. |
| [Development snapshots](local-ui-development.md) and working databases | Retain | Verify current selection, sockets, unique writes, exact dump and isolated restore. A missing pointer proves nothing. |
| Archives, historic installations, cutover material and backup relocations | Retain | Map release, migration, data and rollback dependencies. Verify independent recovery before any retirement proposal. |
| Reports, test output, builds and unknown paths | Retain | Identify owners, editable inputs and links to previous results. Preserve unique and referenced evidence. |
| Lint cache | Review only | Only numeric entries under a version directory in a marked, stable Ruff cache qualify. Rerunning Ruff rebuilds them. |

Paths are inspected relative to open directories. The walker skips symlink
targets and other devices. It excludes unfamiliar cache layouts, other
owners, shared files, missing process visibility, open paths and changed
metadata from proposals. Process inspection cannot cover every other account
or a later change. Each decision expires on a path, metadata, owner or
dependency change. Recheck paths and stop local writers before a separately
authorized removal. Never feed this JSON directly to a deletion command.

## Preventing growth

Check free space before every snapshot pull and restore. Record which dump,
database and app revision form a recoverable set when selecting a new
snapshot. Reuse a suitable frozen snapshot for UI work. Keep one private
evidence directory per assignment, point to existing immutable records and
use disposable storage for fixtures. Compare the next inventory to the last
one after large builds or database work. Escalate space pressure before a
new copy exhausts the room for an independent restore. Keep host retention
and [archive operations](odds-archive-operations.md) separate.
