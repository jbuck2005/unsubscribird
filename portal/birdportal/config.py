"""Settings from environment variables (see portal/.env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


@dataclass
class Settings:
    data: Path = field(default_factory=lambda: Path(_env("PORTAL_DATA", "/data")))
    address: str = field(default_factory=lambda: _env("PORTAL_ADDRESS", "localhost").lower())   # birds.example.org
    name: str = field(default_factory=lambda: _env("PORTAL_NAME", "un-subscribird"))
    keep_days: int = field(default_factory=lambda: int(_env("PORTAL_KEEP_DAYS", "365")))
    max_bytes: int = field(default_factory=lambda: int(float(_env("PORTAL_MAX_GB", "20")) * 10**9))
    # Only for emailing invites, and only the `invite` container is given these (compose.yaml).
    smtp_host: str = field(default_factory=lambda: _env("PORTAL_SMTP_HOST"))
    smtp_port: int = field(default_factory=lambda: int(_env("PORTAL_SMTP_PORT", "465")))
    smtp_user: str = field(default_factory=lambda: _env("PORTAL_SMTP_USER"))
    smtp_password: str = field(default_factory=lambda: _env("PORTAL_SMTP_PASSWORD"))
    mail_from: str = field(default_factory=lambda: _env("PORTAL_SMTP_FROM") or _env("PORTAL_SMTP_USER"))
    max_clip: int = field(default_factory=lambda: int(float(_env("PORTAL_MAX_CLIP_MB", "100")) * 10**6))

    @property
    def url(self) -> str:
        return f"https://{self.address}"


settings = Settings()
