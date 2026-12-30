#!/bin/sh
# The same lock supplies Actions and clean Docker builds. Cache contents
# are untrusted. Only the explicitly named files can reach apk.
set -eu
cd "$(dirname "$0")"
mkdir -p packages
cd packages
set --
while read -r _ file; do
    if [ ! -f "$file" ]; then
        echo "Fetching locked Alpine package $file"
        wget -T 5 -t 2 -O "$file.part" "https://cdn.alpinelinux.org/v3.25/main/x86_64/$file"
        mv "$file.part" "$file"
    fi
    set -- "$@" "./$file"
done < ../SHA256SUMS
sha256sum -c ../SHA256SUMS
if [ "${INSTALL_APKS:-}" = 1 ]; then
    apk add --no-network --no-cache "$@"
fi
