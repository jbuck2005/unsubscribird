"""Login for the Settings area (/admin). The kids' page, clips and pictures stay public.

* Password: UNSUB_ADMIN_PASSWORD (stack .env). If it isn't set, nobody can log in (the Settings area stays
  locked) unless UNSUB_AUTH=off, which tests use.
* Session: a signed cookie (HMAC-SHA256 with a random secret kept in the data folder), valid 30 days. Each login
  has its own random number in it; logging out writes that number to a list in the data folder, so a copy of the
  cookie stops working too (until 0.32 only the browser forgot it).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from collections import deque
from pathlib import Path

from .config import env, settings


def cookie_name(ha_id: str) -> str:
    """Browsers share cookies between the ports of one computer, so a second station there needs its own name, or
    logging in to one would log you out of the other."""
    return OLD_COOKIE if ha_id == "unsubscribird" else f"{OLD_COOKIE}_{re.sub(r'[^A-Za-z0-9_-]', '_', ha_id)}"


OLD_COOKIE = "wbs_session"
COOKIE = cookie_name(settings.ha_id)
MAX_AGE = 30 * 86400

# Public: the kids' page and what it needs. Everything else under /admin and /api is protected.
PUBLIC_PREFIXES = ("/static/", "/img/", "/clips/", "/api/public/", "/login", "/logout", "/favicon")
PUBLIC_EXACT = {"/", "/gallery", "/collection", "/healthz"}
# With "login for every page" (public_footage = login): only what the login page itself needs.
LOGIN_ONLY_PREFIXES = ("/static/", "/login", "/logout", "/favicon")
LOGIN_ONLY_EXACT = {"/healthz"}


class Auth:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self._secret: bytes | None = None
        self._ended: dict[str, int] | None = None      # logged-out sessions: their number -> when they'd have expired
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return env("UNSUB_AUTH", "on").lower() not in ("off", "0", "false", "no")

    @property
    def password(self) -> str:
        return env("UNSUB_ADMIN_PASSWORD")

    def secret(self) -> bytes:
        if self._secret is None:
            p = self.data_dir / "session_secret"
            try:
                self._secret = p.read_bytes()
            except FileNotFoundError:
                p.parent.mkdir(parents=True, exist_ok=True)
                self._secret = secrets.token_bytes(32)
                p.write_bytes(self._secret)
                os.chmod(p, 0o600)
        return self._secret

    def key(self) -> bytes:
        """What sessions are signed with: the secret and the password together, so changing the password ends
        every session made with the old one."""
        return hashlib.sha256(self.secret() + b"|" + self.password.encode()).digest()

    def check_password(self, given: str) -> bool:
        return bool(self.password) and hmac.compare_digest(given.encode(), self.password.encode())

    def make_cookie(self, now: float | None = None) -> str:
        exp = int((now or time.time()) + MAX_AGE)
        msg = f"admin|{exp}|{secrets.token_hex(8)}".encode()
        sig = hmac.new(self.key(), msg, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(msg + b"|" + sig).decode()

    def _read(self, cookie: str | None, now: float | None = None) -> tuple[str, int] | None:
        """(session number, expiry) of a cookie we signed that hasn't expired, else None. A cookie from before 0.32
        has no number and isn't accepted: one more login after the update."""
        if not cookie:
            return None
        try:
            raw = base64.urlsafe_b64decode(cookie.encode())
            user, exp, sid, sig = raw.split(b"|", 3)
            msg = user + b"|" + exp + b"|" + sid
            good = hmac.compare_digest(sig, hmac.new(self.key(), msg, hashlib.sha256).digest())
            if good and user == b"admin" and int(exp) > (now or time.time()):
                return sid.decode(), int(exp)
        except (ValueError, TypeError):
            pass
        return None

    def valid(self, cookie: str | None, now: float | None = None) -> bool:
        session = self._read(cookie, now)
        return session is not None and session[0] not in self.ended()

    # ---- logged-out sessions ------------------------------------------------------
    def ended(self) -> dict[str, int]:
        if self._ended is None:
            try:
                data = json.loads((self.data_dir / "sessions_ended.json").read_text())
                self._ended = {str(k): int(v) for k, v in data.items()}
            except (OSError, ValueError, AttributeError, TypeError):
                self._ended = {}
        return self._ended

    def end(self, cookie: str | None, now: float | None = None) -> None:
        """Log this session out for good. Only a cookie we signed is noted, so nobody can fill the list; sessions
        that have expired anyway are dropped from it."""
        session = self._read(cookie, now)
        if session is None:
            return
        with self._lock:
            kept = {sid: exp for sid, exp in self.ended().items() if exp > (now or time.time())}
            kept[session[0]] = session[1]
            self._ended = kept
            p = self.data_dir / "sessions_ended.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(kept))
            os.chmod(tmp, 0o600)
            tmp.replace(p)

    def logged_in(self, cookies: dict[str, str]) -> bool:
        """A login under the old cookie name still counts. Another station's never does: it has its own secret."""
        return self.valid(cookies.get(COOKIE)) or self.valid(cookies.get(OLD_COOKIE))

    def is_public(self, path: str, everything_needs_login: bool = False) -> bool:
        if everything_needs_login:
            return path in LOGIN_ONLY_EXACT or path.startswith(LOGIN_ONLY_PREFIXES)
        return path in PUBLIC_EXACT or path.startswith(PUBLIC_PREFIXES)


class RateLimit:
    """At most `limit` hits per client address in a sliding window of `window` seconds, kept in memory only (a
    restart forgets it). Behind a reverse proxy every client shares the proxy's address, so the limit is shared:
    ten wrong passwords from anyone hold up everyone's login for the window (the README says so)."""

    MAX_CLIENTS = 4096   # addresses remembered; the oldest go first, so a flood of addresses can't eat memory

    def __init__(self, limit: int, window: float) -> None:
        self.limit, self.window = limit, window
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def _recent(self, client: str, now: float) -> deque:
        q = self._hits.get(client)
        if q is None:
            return deque()
        while q and q[0] <= now - self.window:
            q.popleft()
        if not q:
            self._hits.pop(client, None)
        return q

    def blocked(self, client: str, now: float | None = None) -> bool:
        with self._lock:
            return len(self._recent(client, now or time.time())) >= self.limit

    def hit(self, client: str, now: float | None = None) -> None:
        now = now or time.time()
        with self._lock:
            self._recent(client, now)
            if client not in self._hits and len(self._hits) >= self.MAX_CLIENTS:
                self._hits.pop(next(iter(self._hits)))
            self._hits.setdefault(client, deque()).append(now)

    def clear(self, client: str) -> None:
        with self._lock:
            self._hits.pop(client, None)
