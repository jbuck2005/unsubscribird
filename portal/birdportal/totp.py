"""Codes from an authenticator app: RFC 6238 as every such app does it (SHA-1, 6 digits, a new code every 30 seconds)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from urllib.parse import quote

PERIOD = 30


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code(secret: str, step: int) -> str:
    mac = hmac.digest(base64.b32decode(secret), step.to_bytes(8, "big"), hashlib.sha1)
    at = mac[-1] & 15
    return f"{(int.from_bytes(mac[at:at + 4], 'big') & 0x7FFFFFFF) % 10**6:06d}"


def matches(secret: str, typed: str, now: float | None = None) -> int | None:
    """The 30-second step the code belongs to, or None. One step early or late is fine: clocks differ."""
    typed = "".join(typed.split())
    if not (typed.isascii() and typed.isdigit()):
        return None
    step = int((now or time.time()) // PERIOD)
    return next((s for s in (step, step - 1, step + 1) if hmac.compare_digest(code(secret, s), typed)), None)


def link(secret: str, site: str, name: str) -> str:
    """What the QR code holds."""
    return f"otpauth://totp/{quote(site, safe='')}:{quote(name, safe='')}?secret={secret}&issuer={quote(site, safe='')}"
