#!/bin/sh
# The same lock supplies Actions and clean Docker builds. Cache contents
# are untrusted. Only the explicitly named files can reach apk.
set -eu
cd "$(dirname "$0")"
install=${1:-}
mkdir -p packages
cd packages
set --
while read -r _ file || [ -n "$file" ]; do
    case "$file" in
        */*|*[!a-zA-Z0-9._+-]*|"") exit 3 ;;
        *.apk) ;;
        *) exit 3 ;;
    esac
    [ ! -L "$file" ] && [ ! -L "$file.part" ] || exit 3
    if [ ! -f "$file" ]; then
        echo "Fetching locked Alpine package $file"
        wget -T 5 -t 2 -O "$file.part" "https://cdn.alpinelinux.org/v3.25/main/x86_64/$file" || exit 2
        mv "$file.part" "$file"
    fi
    set -- "$@" "./$file"
done < ../SHA256SUMS
[ "$#" -gt 0 ] && sha256sum -c ../SHA256SUMS || exit 3
if [ "$install" = --install ]; then
    apk add --no-network --no-cache "$@"
fi
