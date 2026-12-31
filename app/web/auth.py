"""Login for the web pages: one password, one signed session cookie.

Nothing here opens by default. With no password hash or no session secret
configured, every protected page answers 503.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import os
import time
from collections import deque

from fastapi import HTTPException, Request, Response

from app.config import settings

COOKIE = "brief_session"
SESSION_SECONDS = 30 * 24 * 3600
RENEW_AFTER = 24 * 3600  # a session older than this gets a fresh 30 days when it is used

SCRYPT_N, SCRYPT_R, SCRYPT_P, KEY_LEN = 2**14, 8, 1, 32

ADDRESS_LIMIT, ADDRESS_WINDOW = 5, 15 * 60
GLOBAL_LIMIT, GLOBAL_WINDOW = 30, 3600


class LoginRequired(Exception):
    """Raised for a page request with no valid session; the app turns it into a redirect."""

    def __init__(self, next_path: str):
        self.next_path = next_path


# ---- password

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=KEY_LEN)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${key.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, key = stored.split("$")
        if scheme != "scrypt":
            return False
        want = bytes.fromhex(key)
        got = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(want)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, want)


# ---- session cookie: "<expiry>.<created>.<signature>", the times signed with SESSION_SECRET

def _sign(payload: str) -> str:
    return hmac.new(settings.session_secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_session(now: float | None = None) -> str:
    now = int(now or time.time())
    payload = f"{now + SESSION_SECONDS}.{now}"
    return f"{payload}.{_sign(payload)}"


def read_session(token: str | None, now: float | None = None) -> int | None:
    """The time the session was made, or None when it is missing, forged or expired."""
    if not token or not settings.session_secret:
        return None
    try:
        expiry, created, signature = token.split(".")
        if not hmac.compare_digest(signature, _sign(f"{expiry}.{created}")):
            return None
        if int(expiry) <= (now or time.time()):
            return None
        return int(created)
    except ValueError:
        return None


def set_session_cookie(response: Response) -> None:
    response.set_cookie(
        COOKIE, make_session(), max_age=SESSION_SECONDS,
        httponly=True, secure=True, samesite="lax", path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/", httponly=True, secure=True, samesite="lax")


# ---- who is asking, and how many times they have failed

def client_address(request: Request) -> str:
    """The visitor's address. nginx sets X-Real-IP from Cloudflare's own header."""
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "")


def _bucket(address: str) -> str:
    """One bucket per IPv4 address, or per IPv6 /64 (one household or phone)."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address or "unknown"
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False).network_address)
    return str(ip)


class Lockout:
    def __init__(self):
        self._by_address: dict[str, deque[float]] = {}
        self._all: deque[float] = deque()

    def reset(self) -> None:
        self._by_address.clear()
        self._all.clear()

    @staticmethod
    def _trim(times: deque[float], window: int, now: float) -> None:
        while times and times[0] <= now - window:
            times.popleft()

    def locked(self, address: str, now: float | None = None) -> bool:
        now = now or time.time()
        mine = self._by_address.get(_bucket(address), deque())
        self._trim(mine, ADDRESS_WINDOW, now)
        self._trim(self._all, GLOBAL_WINDOW, now)
        return len(mine) >= ADDRESS_LIMIT or len(self._all) >= GLOBAL_LIMIT

    def record_failure(self, address: str, now: float | None = None) -> None:
        now = now or time.time()
        self._by_address.setdefault(_bucket(address), deque()).append(now)
        self._all.append(now)
        # forget addresses whose failures have all aged out
        for key in [k for k, v in self._by_address.items() if v[-1] <= now - ADDRESS_WINDOW]:
            del self._by_address[key]


lockout = Lockout()


# ---- guards

def configured() -> bool:
    return bool(settings.dash_password_hash and settings.session_secret)


def safe_next(path: str | None, default: str = "/brief") -> str:
    """Only a path on this site: one leading slash, no backslash, no control characters."""
    if not path or not path.startswith("/") or path.startswith("//"):
        return default
    if "\\" in path or any(ord(c) < 32 for c in path):
        return default
    return path


def require_login(request: Request, response: Response) -> None:
    """Dependency for every private page."""
    if not configured():
        raise HTTPException(status_code=503, detail="Login is not set up")
    created = read_session(request.cookies.get(COOKIE))
    if created is None:
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        raise LoginRequired(safe_next(target))
    response.headers["Cache-Control"] = "private, no-store"
    if time.time() - created > RENEW_AFTER:
        set_session_cookie(response)


async def check_password(password: str) -> bool:
    # scrypt is deliberately slow; keep it off the event loop
    return await asyncio.to_thread(verify_password, password, settings.dash_password_hash)
