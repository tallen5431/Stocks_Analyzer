"""App access token: every /api/* request must send `Authorization: Bearer <token>`.

The token comes from STOCKS_APP_TOKEN, or else from data/secrets/app_token, which
is generated on first start. The browser stores it after you sign in once.
A header (not a cookie) is used, so other websites can't make requests on your
behalf (no CSRF), and DNS-rebinding pages can't read it.
"""
from __future__ import annotations

import hmac
import os
import secrets
import time
from collections import defaultdict, deque

from . import config

MAX_FAILURES = 10          # per client IP ...
FAILURE_WINDOW = 600       # ... within 10 minutes, then 429 until the window passes
_failures: dict[str, deque] = defaultdict(deque)


def secrets_dir():
    d = config.ensure_data_dir() / "secrets"
    d.mkdir(mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def token_file():
    return secrets_dir() / "app_token"


def load_or_create_token() -> str:
    env = os.environ.get("STOCKS_APP_TOKEN", "").strip()
    if env:
        return env
    path = token_file()
    if path.exists():
        return path.read_text().strip()
    token = secrets.token_urlsafe(24)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    print(f"[auth] Generated an app token. Show it with:  cat {path}")
    return token


def throttled(ip: str) -> bool:
    q = _failures[ip]
    now = time.time()
    while q and now - q[0] > FAILURE_WINDOW:
        q.popleft()
    return len(q) >= MAX_FAILURES


def check(header_value: str | None, expected: str, ip: str) -> int:
    """Returns an HTTP status: 200 ok, 401 bad/missing token, 429 throttled."""
    supplied = ""
    if header_value and header_value.lower().startswith("bearer "):
        supplied = header_value[7:].strip()
    if not supplied:
        return 401  # not signed in yet: not a guess, so don't count it toward the throttle
    if throttled(ip):
        return 429
    if supplied and hmac.compare_digest(supplied.encode(), expected.encode()):
        return 200
    _failures[ip].append(time.time())
    return 401
