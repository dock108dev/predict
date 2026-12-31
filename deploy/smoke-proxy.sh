#!/usr/bin/env bash
set -euo pipefail

caddy=${CADDY_BIN:-caddy}
command -v "$caddy" >/dev/null || { echo 'Caddy is required for the proxy smoke test.' >&2; exit 1; }
work=$(mktemp -d)
proxy_pid=
backend_pid=
admin="unix/$work/caddy-admin.sock"
cleanup() {
    if [[ -n "$proxy_pid" ]]; then
        kill "$proxy_pid" 2>/dev/null || true
        wait "$proxy_pid" 2>/dev/null || true
    fi
    if [[ -n "$backend_pid" ]]; then
        kill "$backend_pid" 2>/dev/null || true
        wait "$backend_pid" 2>/dev/null || true
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT

password=proxy-smoke-fixture
# Deliberately cheap fixture hashes keep dozens of disposable sign-ins
# proportional to the proxy behavior under test.
hash='$2b$04$kZ3fvh2LgfFS1Vfowc4YCOOtjWU.fRz2UoE0m.8AQoYCQecdq6GlO'
printf 'fixture %s\n' "$hash" > "$work/predict-auth"
chmod 0600 "$work/predict-auth"
printf '%s\n' 2000000000 > "$work/clock"
python - "$work" "$password" >"$work/backend.log" 2>&1 <<'PYFIXTURE' &
from hmac import compare_digest
from pathlib import Path
import sys
from aiohttp import web

from app.dashboard.local_security import check_browser
from app.dashboard.owner_session import OwnerSessions, bcrypt_matches, remember_session

folder = Path(sys.argv[1])
fixture_hash = (folder / "predict-auth").read_bytes().split()[1]

def check(password, password_hash):
    if sys.platform.startswith("linux"):
        return bcrypt_matches(password, password_hash)
    return compare_digest(fixture_hash, password_hash) and compare_digest(password, sys.argv[2].encode())

@web.middleware
async def verify_request(request, handler):
    check_browser(request)
    if request.headers.get("Authorization") or request.headers.get("Cookie"):
        raise web.HTTPInternalServerError(reason="Proxy credentials leaked into an application route")
    return await handler(request)

sessions = OwnerSessions(folder / "predict-auth", folder / "sessions.sqlite3",
                         clock=lambda: int((folder / "clock").read_text()), check=check)
app = web.Application(middlewares=[sessions.protect, verify_request])
app.on_response_prepare.append(remember_session)

async def response(_request):
    return web.Response(text="Healthy fixture")

app.router.add_route("*", "/{path:.*}", response)
web.run_app(app, host="127.0.0.1", port=18785, path=folder / "web.sock", access_log=None)
PYFIXTURE
backend_pid=$!
for _ in {1..30}; do
    [[ ! -S "$work/web.sock" ]] || break
    if ! kill -0 "$backend_pid" 2>/dev/null; then cat "$work/backend.log" >&2; exit 1; fi
    sleep 0.1
done
{
    printf '{\n\tadmin %s\n}\n' "$admin"
    sed -e 's|^predict\.dock108\.dev {|http://localhost:18784 {|' \
        -e "s|unix//run/predict-owner-proxy/web.sock|unix/$work/web.sock|" deploy/predict.Caddyfile
} > "$work/Caddyfile"

"$caddy" validate --config "$work/Caddyfile"
"$caddy" run --config "$work/Caddyfile" > "$work/caddy.log" 2>&1 &
proxy_pid=$!
base=http://localhost:18784
for _ in {1..30}; do
    if [[ $(curl --max-time 1 -s -o /dev/null -w '%{http_code}' -u "fixture:$password" "$base/" || true) == 200 ]]; then break; fi
    if ! kill -0 "$proxy_pid" 2>/dev/null; then cat "$work/caddy.log" >&2; exit 1; fi
    sleep 0.2
done

check() {
    local expected=$1 method=$2 path=$3 actual
    shift 3
    local method_args=(-X "$method")
    if [[ $method == HEAD ]]; then method_args=(--head); fi
    if [[ $method == POST || $method == DELETE ]]; then method_args+=(-H 'Content-Type: application/json'); fi
    actual=$(curl --max-time 3 -sS -o /dev/null -D "$work/headers" -w '%{http_code}' \
        "${method_args[@]}" "$@" "$base$path")
    if [[ "$actual" != "$expected" ]]; then
        printf '%s %s returned %s, expected %s\n' "$method" "$path" "$actual" "$expected" >&2
        exit 1
    fi
    if [[ "$expected" == 401 ]]; then
        grep -qi '^www-authenticate: Basic' "$work/headers"
        if grep -qi '^set-cookie:' "$work/headers"; then
            echo 'Rejected credentials unexpectedly issued a remembered login.' >&2
            exit 1
        fi
    elif grep -qi '^www-authenticate:' "$work/headers"; then
        printf '%s %s unexpectedly requested authentication\n' "$method" "$path" >&2
        exit 1
    fi
}

for path in / /data /games /watchlist /paper-trading /api/paper-trading/state /experiments /opportunities /ev /arbs /browse-odds /game /replay /about /trading-fees \
            /research /admin /my-bets /raw-odds /odds /coverage /current/coverage /scanner \
            '/admin?section=operations' '/admin?section=market-coverage' '/admin?section=data-flow' \
            /api/trading-fees /api/pregame /api/pregame/updates /api/health \
            /api/comparison-current /api/comparison-current/updates /api/comparison-current/selection \
            /api/comparison-snapshot/details /api/odds-replay /api/odds-replay/details \
            /api/research/catalog /api/research/input /api/research/export /api/research/coverage /api/research/data/pulls \
            /api/research/cohorts /api/research/experiment /api/research/workspace/landing \
            /api/research/workspace/experiment-comparison /api/research/workspace/campaigns/example/analytics \
            /api/research/dashboard /api/research/markets /api/bet-journal /api/admin/status \
            /view/current/desk.js /view/current/research.js /view/current/admin.html \
            /view/current/raw-odds.html /view/current/predict-icon.png /view/current/sora-400.ttf \
            /style.css /shared-state.js /favicon.ico /apple-touch-icon.png \
            /apple-touch-icon-precomposed.png /manifest.webmanifest /future/private/feature; do
    check 401 GET "$path"
    check 401 HEAD "$path"
done

for path in /api/comparison-current/lease /api/admin/current /api/comparison-current/settings \
            /api/bet-journal /api/research/read /future/private/feature; do
    check 401 POST "$path" -H 'Origin: https://predict.dock108.dev'
    check 401 DELETE "$path" -H 'Origin: https://predict.dock108.dev'
done
check 401 OPTIONS /api/research/catalog
for path in / /research /api/research/catalog /api/admin/current /view/current/research.js /favicon.ico; do
    check 401 GET "$path" -u fixture:wrong-password
done
check 401 GET / -u "unknown:$password"

check 403 GET / -H 'Origin: https://unrelated.invalid'
check 403 GET /research -u "fixture:$password" -H 'Origin: https://unrelated.invalid'
check 403 POST /api/admin/current -u "fixture:$password" -H 'Origin: https://unrelated.invalid'

# The fixture backend returns 500 if credentials leak upstream, the loopback Host
# binding changes, or the public Origin is not rewritten for the app boundary.
for path in / /data /games /watchlist /paper-trading /api/paper-trading/state /experiments /research /opportunities /api/pregame /api/health /api/research/catalog /api/research/data/pulls \
            /api/research/experiment /api/research/export /api/research/workspace/landing \
            /api/research/dashboard /api/research/markets /my-bets /api/bet-journal \
            /admin '/admin?section=operations' '/admin?section=market-coverage' /api/admin/status /view/current/research.js /view/current/predict-icon.png \
            /manifest.webmanifest /future/private/feature; do
    check 200 GET "$path" -u "fixture:$password"
done
check 200 HEAD /api/research/catalog -u "fixture:$password"
check 200 GET /research -u "fixture:$password" -H 'Origin: https://predict.dock108.dev'
check 200 POST /api/comparison-current/lease -u "fixture:$password" -H 'Origin: https://predict.dock108.dev'
check 200 DELETE /api/comparison-current/lease -u "fixture:$password" -H 'Origin: https://predict.dock108.dev'
for path in /favicon.ico /apple-touch-icon.png /apple-touch-icon-precomposed.png; do
    check 302 GET "$path" -u "fixture:$password"
    grep -qi '^location: /view/current/predict-icon.png' "$work/headers"
done

# Separate curl processes reuse only the persistent cookie jar, never Basic
# credentials or an in-memory HTTP authentication session. localhost permits
# Secure cookie testing without sharing the production owner's credential.
check 200 GET /research -u "fixture:$password" --cookie-jar "$work/cookies"
for attribute in '__Host-predict_owner=' 'Max-Age=2592000' 'Path=/' 'Secure' 'HttpOnly' 'SameSite=Lax'; do
    grep -qi "$attribute" "$work/headers"
done
for path in / /data /research /api/research/catalog /api/research/data/pulls /api/health /view/current/research.js; do
    check 200 GET "$path" --cookie "$work/cookies"
    if grep -qi '^set-cookie:' "$work/headers"; then
        echo 'A remembered request unexpectedly replaced its login cookie.' >&2
        exit 1
    fi
    grep -qi '^cache-control: private, no-store' "$work/headers"
done
check 200 POST /api/admin/current --cookie "$work/cookies" -H 'Origin: https://predict.dock108.dev'
check 403 GET /research --cookie "$work/cookies" -H 'Origin: https://unrelated.invalid'
check 401 GET /research -H 'Cookie: __Host-predict_owner=wrong'
check 401 GET /research -H 'Cookie: unrelated=present'
check 200 GET /api/owner-session -u "fixture:$password" --cookie-jar "$work/sibling"
other=$(curl --max-time 3 -fsS --cookie "$work/sibling" "$base/api/owner-session" |
    python -c 'import json,sys; print(next(s["id"] for s in json.load(sys.stdin)["sessions"] if s["current"]))')
check 204 POST /api/owner-session/revoke --cookie "$work/cookies" \
    -H 'Origin: https://predict.dock108.dev' --data "{\"id\":\"$other\"}"
check 401 GET /research --cookie "$work/sibling"
check 200 GET /research --cookie "$work/cookies"
check 200 GET /research -u "fixture:$password" --cookie-jar "$work/sibling"
check 204 POST /api/owner-session/revoke --cookie "$work/cookies" \
    -H 'Origin: https://predict.dock108.dev' --data '{}'
check 401 GET /research --cookie "$work/cookies"
check 200 GET /research --cookie "$work/sibling"
printf '%s\n' 2002592001 > "$work/clock"
check 401 GET /research --cookie "$work/sibling"
check 200 GET /research -u "fixture:$password" --cookie-jar "$work/rotated"
next_hash='$2b$04$kZ3fvh2LgfFS1Vfowc4YCOisZ0iW7nWwa7jrHJKKRvF61hX.pvHy6'
printf 'fixture %s\n' "$next_hash" > "$work/predict-auth.new"
chmod 0600 "$work/predict-auth.new"
mv "$work/predict-auth.new" "$work/predict-auth"
check 401 GET /research --cookie "$work/rotated"
check 401 GET /research -u "fixture:$password"
if [[ $(uname -s) == Linux ]]; then
    check 200 GET /research -u fixture:another-disposable-passphrase --cookie-jar "$work/current"
else
    cp "$work/rotated" "$work/current"
    printf 'fixture %s\n' "$hash" > "$work/predict-auth"
    check 200 GET /research -u "fixture:$password" --cookie-jar "$work/current"
fi

cp "$work/Caddyfile" "$work/rollback.Caddyfile"
sed '/import predict_backend/i\
        header X-Predict-Reload fixture
' "$work/rollback.Caddyfile" > "$work/candidate.Caddyfile"
"$caddy" reload --address "$admin" --config "$work/candidate.Caddyfile" --adapter caddyfile
check 200 GET /api/health --cookie "$work/current"
grep -qi '^X-Predict-Reload: fixture' "$work/headers"
"$caddy" reload --address "$admin" --config "$work/rollback.Caddyfile" --adapter caddyfile
check 200 GET /api/health --cookie "$work/current"
if grep -qi '^X-Predict-Reload:' "$work/headers"; then
    echo 'Rollback left the candidate proxy header active.' >&2
    exit 1
else
    # grep status 1 alone proves absence. A read error must fail the smoke.
    [[ $? == 1 ]]
fi
check 401 GET /api/health
printf 'fixture %s\n' "$hash" > "$work/predict-auth.new"
chmod 0600 "$work/predict-auth.new"
mv "$work/predict-auth.new" "$work/predict-auth"
check 401 GET /research --cookie "$work/rotated"
check 200 GET /research -u "fixture:$password"
[[ $(curl --max-time 3 -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18785/api/health) == 200 ]]
[[ $(curl --max-time 3 -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18785/research) == 403 ]]
echo 'Owner sign-in, expiry, revocation, password change, Unix proxy and admin reload/rollback passed.'
