#!/usr/bin/env bash
# Run locally on the deployment host as the owner of the managed release files.
# Pause the forced-command key and drain old commands before running this.
set -euo pipefail
umask 077

if [[ $# != 3 || ! $3 =~ ^[a-f0-9]{64}$ ]]; then
    echo 'Usage: bootstrap-release.sh HOST_ROOT CHECKED_RELEASE_SCRIPT EXPECTED_SHA256' >&2
    exit 2
fi
release_root=$1
checked_script=$2
expected=$3
installed="$release_root/release.sh"
[[ -d $release_root && -O $release_root && ! -L $release_root ]]
[[ -f $installed && -O $installed && ! -L $installed ]]
[[ -f $checked_script && ! -L $checked_script && ! -L $release_root/deploy.lock ]]

exec 9>"$release_root/deploy.lock"
flock -x 9
for marker in staging-channel/active.json installed-release.json; do
    if [[ -e $release_root/$marker || -L $release_root/$marker ]]; then
        echo 'Bootstrap refused. Reconcile staging ownership and any existing receipt first.' >&2
        exit 1
    fi
done
staged=$(mktemp "$release_root/.bootstrap.XXXXXXXX")
trap 'rm -f -- "$staged"' EXIT
install -m 0755 "$checked_script" "$staged"
if [[ $(sha256sum < "$staged") != "$expected  -" ]] ||
    ! bash -n "$staged" ||
    ! grep -Fxq 'RELEASE_PROTOCOL_VERSION=2' "$staged" ||
    ! grep -Fxq 'DATABASE_TRANSITION_VERSION=1' "$staged" ||
    ! grep -Fxq 'COLLECTION_CONTINUITY_VERSION=1' "$staged" ||
    ! grep -Fxq 'COLLECTOR_DRAIN_VERSION=1' "$staged" ||
    ! grep -Fq 'predict-observe-v1' "$staged"; then
    echo 'Checked inventory, database and collector guard with matching SHA-256 required.' >&2
    exit 1
fi
if ! cmp -s "$staged" "$installed"; then
    mv -- "$staged" "$installed"
fi
printf 'Installed protocol v2 release guard (%s).\n' "$expected"
