"""Server-side remembered sign-in for the Caddy-protected owner workspace."""

import asyncio
from contextlib import closing, contextmanager
import ctypes
from functools import lru_cache
from hashlib import sha256
from hmac import compare_digest
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import sqlite3
import stat
import sysconfig
from threading import Lock
from time import time

from aiohttp import BasicAuth, web
from multidict import CIMultiDict

from .local_security import HEADERS

COOKIE_NAME = "__Host-predict_owner"
SESSION_SECONDS = 30 * 24 * 60 * 60
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
SESSION_ID = re.compile(r"[0-9a-f]{64}")
BCRYPT = re.compile(rb"\$2[aby]\$(?:0[4-9]|1[0-4])\$[A-Za-z0-9./]{53}")
SESSION_PATH = "/api/owner-session"
REVOKE_PATH = "/api/owner-session/revoke"
ICONS = {"/favicon.ico", "/apple-touch-icon.png", "/apple-touch-icon-precomposed.png"}
CRYPT_LOCK = Lock()


@lru_cache(maxsize=1)
def crypt():
    # musl exports crypt directly. Debian supplies it through libxcrypt.
    # Both implementations return shared storage protected by CRYPT_LOCK.
    musl = (sysconfig.get_config_var("HOST_GNU_TYPE") or "").endswith("-linux-musl")
    function = ctypes.CDLL(None if musl else "libcrypt.so.1").crypt
    function.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    function.restype = ctypes.c_char_p
    return function


def bcrypt_matches(password, password_hash):
    with CRYPT_LOCK:
        encoded = crypt()(password, password_hash)
        return encoded is not None and compare_digest(encoded, password_hash)


class OwnerSessions:
    def __init__(self, credentials, store, *, clock=time, check=bcrypt_matches):
        self.credentials = Path(credentials)
        self.store = Path(store)
        self.clock = clock
        self.check = check
        self.verification = asyncio.Semaphore(1)
        descriptor = os.open(self.store, os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
        os.close(descriptor)
        with self.connection() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS session (
                    digest TEXT PRIMARY KEY,
                    password_epoch TEXT NOT NULL,
                    expires INTEGER NOT NULL
                )
            """)

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.store, timeout=0.1)) as db, db:
            yield db

    def password(self):
        descriptor = os.open(self.credentials, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as handle:
            info = os.fstat(handle.fileno())
            value = handle.read(1025) if stat.S_ISREG(info.st_mode) else b""
        fields = value.split()
        if len(value) > 1024 or len(fields) != 2 or not BCRYPT.fullmatch(fields[1]):
            raise ValueError("Invalid owner credential file")
        revision = f"{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}".encode()
        return fields[0], fields[1], sha256(value + b"\0" + revision).hexdigest()

    def valid(self, token, epoch):
        if not token or not TOKEN_PATTERN.fullmatch(token):
            return False
        with self.connection() as db:
            return db.execute(
                "SELECT 1 FROM session WHERE digest=? AND password_epoch=? AND expires>?",
                (sha256(token.encode()).hexdigest(), epoch, self.clock()),
            ).fetchone() is not None

    def issue(self, epoch):
        token = token_urlsafe(32)
        with self.connection() as db:
            db.execute("DELETE FROM session WHERE expires<=? OR password_epoch<>?", (self.clock(), epoch))
            db.execute("INSERT INTO session VALUES (?,?,?)",
                       (sha256(token.encode()).hexdigest(), epoch, int(self.clock()) + SESSION_SECONDS))
        return token

    def active(self, token, epoch):
        current = sha256(token.encode()).hexdigest() if token else None
        with self.connection() as db:
            return [
                dict(id=identity, expires=expiry, current=identity == current)
                for identity, expiry in db.execute(
                    "SELECT digest,expires FROM session WHERE password_epoch=? AND expires>? ORDER BY expires",
                    (epoch, self.clock()),
                )
            ]

    def revoke(self, identity, epoch):
        with self.connection() as db:
            db.execute("DELETE FROM session WHERE digest=? AND password_epoch=?", (identity, epoch))

    async def verify_basic(self, header, username, password_hash):
        if not header or len(header) > 512:
            return False
        try:
            auth = BasicAuth.decode(header, encoding="utf-8")
            password = auth.password.encode()
            supplied = auth.login.encode()
        except (ValueError, UnicodeError):
            return False
        if not compare_digest(supplied, username) or b"\0" in password or not 0 < len(password) <= 72:
            return False
        if self.verification.locked():
            raise web.HTTPServiceUnavailable(headers={"Retry-After": "1"})
        from app.owned_work import joined_thread
        async with self.verification:
            return await joined_thread(__name__, "owner_sign_in_after_cancellation", self.check, password, password_hash)

    @web.middleware
    async def protect(self, request, handler):
        address = request.transport.get_extra_info("sockname")
        if isinstance(address, tuple):
            # Only the unexposed container loopback owns this health endpoint.
            if request.method == "GET" and request.path == "/api/health":
                return await handler(request)
            return web.Response(status=403, headers=HEADERS)
        try:
            username, password_hash, epoch = self.password()
            token = request.cookies.get(COOKIE_NAME)
            remembered = self.valid(token, epoch)
            issued = None
            if not remembered:
                if not await self.verify_basic(request.headers.get("Authorization"), username, password_hash):
                    return web.Response(status=401, headers={**HEADERS, "WWW-Authenticate": 'Basic realm="Predict"'})
                if self.password()[2] != epoch:
                    return web.Response(status=401, headers={**HEADERS, "WWW-Authenticate": 'Basic realm="Predict"'})
                if request.path != REVOKE_PATH:
                    issued = self.issue(epoch)
            if request.path == REVOKE_PATH:
                # Revocation requires an intentional browser POST from the app's
                # origin and only affects the cookie presented by that browser.
                from .local_security import PublicRequestError, check_browser, read_json
                check_browser(request)
                if request.method != "POST":
                    return web.Response(status=405, headers={**HEADERS, "Allow": "POST"})
                current = sha256(token.encode()).hexdigest() if remembered else None
                try:
                    body = await read_json(request)
                except PublicRequestError as error:
                    return web.json_response({"error": str(error)}, status=422, headers=HEADERS)
                if not isinstance(body, dict) or set(body) - {"id"}:
                    return web.Response(status=422, headers=HEADERS)
                identity = body.get("id", current)
                if not isinstance(identity, str) or not SESSION_ID.fullmatch(identity):
                    return web.Response(status=422, headers=HEADERS)
                self.revoke(identity, epoch)
                response = web.Response(status=204, headers=HEADERS)
                if identity == current:
                    response.set_cookie(COOKIE_NAME, "", max_age=0, path="/", secure=True, httponly=True, samesite="Lax")
                return response
            if request.path == SESSION_PATH:
                from .local_security import check_browser
                check_browser(request)
                if request.method != "GET":
                    return web.Response(status=405, headers={**HEADERS, "Allow": "GET"})
                response = web.json_response({"sessions": self.active(token if remembered else issued, epoch)}, headers=HEADERS)
                if issued:
                    request["owner_session_issued"] = issued
                return response
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
            from app.diagnostics import failure
            failure(__name__, "owner_session_unavailable", error)
            return web.Response(status=503, headers=HEADERS)
        if issued:
            request["owner_session_issued"] = issued
        if request.method in {"GET", "HEAD"} and request.path in ICONS:
            return web.Response(status=302, headers={**HEADERS, "Location": "/view/current/predict-icon.png"})
        headers = CIMultiDict(request.headers)
        headers.popall("Cookie", None)
        headers.popall("Authorization", None)
        return await handler(request.clone(headers=headers))


async def remember_session(request, response):
    if token := request.get("owner_session_issued"):
        response.headers.add("Set-Cookie", f"{COOKIE_NAME}={token}; Path=/; Max-Age={SESSION_SECONDS}; Secure; HttpOnly; SameSite=Lax")
