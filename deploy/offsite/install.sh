#!/usr/bin/env bash
# Install from a checked Predict web image or an exact checked checkout.
set -euo pipefail
umask 077

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
root=/srv/predict/r2
timer=predict-r2-upload.timer
case "${1:-}" in
    --enable) ;;
    --refresh) systemctl --quiet is-enabled "$timer" || exit 0 ;;
    *) echo 'Use --enable for initial setup or --refresh for a deployment.' >&2; exit 2 ;;
esac
test -f "$root/credentials.json"
test -f "$root/recovery.crt"

staging=$(mktemp -d "$root/.install.XXXXXXXX")
trap 'rm -rf -- "$staging"' EXIT
mkdir "$staging/code"
for name in main.py odds.py database.py checkpoint.py r2_storage.py market_evidence.py; do
    install -m 0600 "$source_dir/$name" "$staging/code/$name"
done
cat > "$staging/code/__main__.py" <<'PYTHON'
from main import main
raise SystemExit(main())
PYTHON
python3 -m zipapp "$staging/code" --output "$staging/uploader.pyz"
python3 "$staging/uploader.pyz" --help >/dev/null
chmod 0600 "$staging/uploader.pyz"
mv -T -- "$staging/uploader.pyz" "$root/uploader.pyz"

changed=0
for unit in predict-r2-upload.service "$timer"; do
    if ! cmp -s "$source_dir/$unit" "/etc/systemd/system/$unit"; then
        install -m 0644 "$source_dir/$unit" "/etc/systemd/system/$unit"
        changed=1
    fi
done
if (( changed )); then systemctl daemon-reload; fi
if [[ $1 == --enable ]]; then
    systemctl enable --now "$timer"
elif (( changed )); then
    systemctl restart "$timer"
fi
systemctl start --no-block predict-r2-upload.service
echo 'Predict R2 upload queued on the server.'
