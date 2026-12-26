"""What the portal keeps: visits, viewers and their logins, in SQLite, with the pictures and clips beside it.

Secrets (the station's key, invites, sign-ins) are kept only as hashes, and passwords only as scrypt, so a copy of
the database signs nobody in.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

DAY = 86400
INVITE_S = 7 * DAY
SESSION_S = 365 * DAY
MIN_PASSWORD = 10
MAX_PASSWORD = 200
MIN_FREE_BYTES = 1_000_000_000      # stop taking uploads when the disk has less than this left
VISIT_ID = re.compile(r"[0-9a-f]{32}")
KINDS = {"jpg": "image/jpeg", "mp4": "video/mp4"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS visits (
    id TEXT PRIMARY KEY,                       -- random, made by the station; says nothing about the camera
    ts REAL NOT NULL, day TEXT NOT NULL, time TEXT NOT NULL,   -- day and time are the feeder's own clock
    species TEXT NOT NULL, also TEXT NOT NULL, feeder TEXT, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS visits_day ON visits(day, ts);
CREATE TABLE IF NOT EXISTS gone (id TEXT PRIMARY KEY);          -- removed here: never taken again
CREATE TABLE IF NOT EXISTS viewers (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, password TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS invites (hash TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
    hash TEXT PRIMARY KEY, viewer INTEGER NOT NULL REFERENCES viewers(id) ON DELETE CASCADE, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY, visit TEXT NOT NULL, kind TEXT NOT NULL, note TEXT NOT NULL, created REAL NOT NULL);
"""


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)
    return f"{salt.hex()}${key.hex()}"


def password_ok(password: str, stored: str) -> bool:
    return hmac.compare_digest(hash_password(password, bytes.fromhex(stored.split("$")[0])), stored)


NOBODY = hash_password(secrets.token_hex(16))    # checked for unknown names, so they take as long as known ones


class Store:
    def __init__(self, folder: Path, keep_days: int = 365, max_bytes: int = 20 * 10**9) -> None:
        self.media = folder / "media"
        self.media.mkdir(parents=True, exist_ok=True)
        self.path = folder / "portal.sqlite3"
        self.keep_days, self.max_bytes = keep_days, max_bytes
        self._local = threading.local()
        with self.tx() as c:
            c.executescript(SCHEMA)
            c.execute("INSERT OR IGNORE INTO meta VALUES ('portal_id', ?)", (secrets.token_hex(16),))
        os.chmod(self.path, 0o600)

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._local.conn = sqlite3.connect(self.path, timeout=30)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA secure_delete=ON")
        return c

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        c = self.conn()
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise

    def one(self, sql: str, *args: Any) -> sqlite3.Row | None:
        return self.conn().execute(sql, args).fetchone()

    def all(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        return self.conn().execute(sql, args).fetchall()

    def meta(self, key: str) -> str | None:
        r = self.one("SELECT value FROM meta WHERE key=?", key)
        return r and r["value"]

    # ---- the station's key ------------------------------------------------------------------------------
    def new_station_key(self) -> str:
        """A new key for the home station. The one before it stops working at once."""
        key = secrets.token_urlsafe(32)
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO meta VALUES ('station_key', ?)", (digest(key),))
        return key

    def station_key_ok(self, key: str) -> bool:
        return hmac.compare_digest(digest(key), self.meta("station_key") or "none")

    # ---- viewers ----------------------------------------------------------------------------------------
    def invite(self, name: str, now: float | None = None) -> str:
        """A one-time code for `name` to choose a password with. For somebody who has one, it is the way to a new one."""
        token = secrets.token_urlsafe(32)
        with self.tx() as c:
            c.execute("DELETE FROM invites WHERE name=? OR expires < ?", (name, now or time.time()))
            c.execute("INSERT INTO invites VALUES (?,?,?)", (digest(token), name, (now or time.time()) + INVITE_S))
        return token

    def invited(self, token: str) -> str | None:
        r = self.one("SELECT name FROM invites WHERE hash=? AND expires > ?", digest(token), time.time())
        return r and r["name"]

    def accept_invite(self, token: str, password: str) -> int | None:
        """Use up the invite and set the password; signs the person out everywhere else. None: no such invite."""
        stored = hash_password(password)
        with self.tx() as c:
            r = c.execute("DELETE FROM invites WHERE hash=? AND expires > ? RETURNING name",
                          (digest(token), time.time())).fetchone()
            if r is None:
                return None
            c.execute("""INSERT INTO viewers(name, password, created) VALUES (?,?,?)
                         ON CONFLICT(name) DO UPDATE SET password=excluded.password""", (r["name"], stored, time.time()))
            viewer = c.execute("SELECT id FROM viewers WHERE name=?", (r["name"],)).fetchone()["id"]
            c.execute("DELETE FROM sessions WHERE viewer=?", (viewer,))
        return viewer

    def check_login(self, name: str, password: str) -> int | None:
        r = self.one("SELECT id, password FROM viewers WHERE name=?", name)
        ok = password_ok(password, r["password"] if r else NOBODY)
        return r["id"] if r and ok else None

    def sign_in(self, viewer: int) -> str:
        token = secrets.token_urlsafe(32)
        with self.tx() as c:
            c.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
            c.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(token), viewer, time.time() + SESSION_S))
        return token

    def signed_in(self, token: str | None) -> str | None:
        """The viewer's name, or None."""
        r = token and self.one("""SELECT v.name FROM sessions s JOIN viewers v ON v.id=s.viewer
                                  WHERE s.hash=? AND s.expires > ?""", digest(token), time.time())
        return r["name"] if r else None

    def sign_out(self, token: str) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM sessions WHERE hash=?", (digest(token),))

    def sign_out_everywhere(self, name: str) -> int:
        with self.tx() as c:
            return c.execute("DELETE FROM sessions WHERE viewer=(SELECT id FROM viewers WHERE name=?)", (name,)).rowcount

    def remove_viewer(self, name: str) -> bool:
        with self.tx() as c:
            known = c.execute("DELETE FROM invites WHERE name=?", (name,)).rowcount
            return c.execute("DELETE FROM viewers WHERE name=?", (name,)).rowcount + known > 0

    # ---- visits -----------------------------------------------------------------------------------------
    def file(self, visit: str, kind: str) -> Path:
        if not VISIT_ID.fullmatch(visit) or kind not in KINDS:
            raise ValueError("bad visit id or kind")
        return self.media / f"{visit}.{kind}"

    def is_gone(self, visit: str) -> bool:
        return self.one("SELECT 1 FROM gone WHERE id=?", visit) is not None

    def put_visit(self, visit: str, v: dict[str, Any]) -> None:
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO visits VALUES (?,?,?,?,?,?,?,?)",
                      (visit, v["ts"], v["day"], v["time"], v["species"], json.dumps(v["also"]), v["feeder"], time.time()))

    def drop_visit(self, visit: str, for_good: bool) -> None:
        """Delete a visit with its files. for_good: the station can't send it again."""
        with self.tx() as c:
            if for_good:
                c.execute("INSERT OR IGNORE INTO gone VALUES (?)", (visit,))
            c.execute("DELETE FROM visits WHERE id=?", (visit,))
        for kind in KINDS:
            self.file(visit, kind).unlink(missing_ok=True)

    def feedback(self, visit: str, kind: str, note: str = "") -> None:
        with self.tx() as c:
            c.execute("INSERT INTO feedback(visit, kind, note, created) VALUES (?,?,?,?)", (visit, kind, note, time.time()))

    def used(self) -> int:
        return sum(f.stat().st_size for f in self.media.iterdir() if f.is_file())

    def has_room(self) -> bool:
        return shutil.disk_usage(self.media).free > MIN_FREE_BYTES

    def tidy(self, now: float | None = None) -> int:
        """Delete visits past the age limit, then the oldest ones until the rest fit the size limit, and files that
        belong to no visit (an upload that broke off a day ago). Returns how many visits went."""
        now = now or time.time()
        old = [r["id"] for r in self.all("SELECT id FROM visits WHERE ts < ?", now - self.keep_days * DAY)]
        for visit in old:
            self.drop_visit(visit, for_good=True)
        used, by_size = self.used(), 0
        for r in self.all("SELECT id FROM visits ORDER BY ts") if used > self.max_bytes else []:
            if used <= self.max_bytes:
                break
            used -= sum(f.stat().st_size for k in KINDS if (f := self.file(r["id"], k)).exists())
            self.drop_visit(r["id"], for_good=True)
            by_size += 1
        known = {r["id"] for r in self.all("SELECT id FROM visits")}
        for f in self.media.iterdir():
            if f.name.split(".")[0] not in known and f.stat().st_mtime < now - DAY:
                f.unlink(missing_ok=True)
        return len(old) + by_size

    def erase(self) -> None:
        """Delete every visit, picture and clip. Viewers and the station's key stay."""
        with self.tx() as c:
            c.execute("INSERT OR IGNORE INTO gone SELECT id FROM visits")
            c.execute("DELETE FROM visits")
            c.execute("DELETE FROM feedback")
        for f in self.media.iterdir():
            f.unlink(missing_ok=True)
