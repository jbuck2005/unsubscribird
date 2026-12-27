"""What the portal keeps: visits, viewers and their logins, in SQLite, with the pictures and clips beside it.

Secrets (the station's key, sign-ins, recovery codes) are kept only as hashes, and passwords only as scrypt, so a copy
of the database signs nobody in. The secret behind a viewer's two-step codes has to be readable, but opens nothing
without their password.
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
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from . import totp

DAY = 86400
INVITE_S = 7 * DAY
STEP_S = 15 * 60               # to choose a username and password, or to type a code
SESSION_S = 90 * DAY           # since the last visit: each one starts it again
DEVICE_S = 365 * DAY           # how long a device that signed in is known as its viewer's
DEVICES = 20                   # known devices kept per viewer, the newest
MIN_PASSWORD = 12
MAX_PASSWORD = 200
RECOVERY_CODES = 8
READABLE = "abcdefghjkmnpqrstuvwxyz23456789"     # no 0/o or 1/l/i: people type these
MIN_FREE_BYTES = 1_000_000_000      # stop taking uploads when the disk has less than this left
DEFAULT_NAME = "un-subscribird"
VISIT_ID = re.compile(r"[0-9a-f]{32}")
KINDS = {"jpg": "image/jpeg", "mp4": "video/mp4"}

CHECKS = threading.BoundedSemaphore(2)   # each password check takes 32 MB for a moment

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
CREATE TABLE IF NOT EXISTS sessions (
    hash TEXT PRIMARY KEY, viewer INTEGER NOT NULL REFERENCES viewers(id) ON DELETE CASCADE, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY, visit TEXT NOT NULL, kind TEXT NOT NULL, note TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS book (id INTEGER PRIMARY KEY CHECK (id = 1), digest TEXT NOT NULL, pages TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS extras (id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL);     -- sent with the book
CREATE TABLE IF NOT EXISTS steps (hash TEXT PRIMARY KEY, kind TEXT NOT NULL, ref TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tries (id INTEGER PRIMARY KEY, who TEXT NOT NULL, at REAL NOT NULL);     -- for the limits
CREATE INDEX IF NOT EXISTS tries_who ON tries(who);
CREATE TABLE IF NOT EXISTS recovery (
    viewer INTEGER NOT NULL REFERENCES viewers(id) ON DELETE CASCADE, hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS devices (       -- devices a viewer signed in on: they keep their own count of wrong passwords
    hash TEXT PRIMARY KEY, viewer INTEGER NOT NULL REFERENCES viewers(id) ON DELETE CASCADE, expires REAL NOT NULL);
"""
# name is the username the viewer chose; person is what whoever runs the portal called them in the invite.
VIEWER_COLUMNS = {"person": "TEXT COLLATE NOCASE", "totp": "TEXT", "totp_new": "TEXT", "totp_last": "INTEGER NOT NULL DEFAULT 0",
                  "admin": "INTEGER NOT NULL DEFAULT 0"}
INVITES = """CREATE TABLE IF NOT EXISTS invites (
    login TEXT PRIMARY KEY COLLATE NOCASE, person TEXT NOT NULL COLLATE NOCASE, password TEXT NOT NULL, expires REAL NOT NULL,
    admin INTEGER NOT NULL DEFAULT 0)"""


class NameTaken(Exception):
    pass


class Busy(Exception):
    """Too many passwords to check at once."""


def readable(n: int) -> str:
    return "".join(secrets.choice(READABLE) for _ in range(n))


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    if not CHECKS.acquire(timeout=5):
        raise Busy
    try:
        key = hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)
    finally:
        CHECKS.release()
    return f"{salt.hex()}${key.hex()}"


def password_ok(password: str, stored: str) -> bool:
    return hmac.compare_digest(hash_password(password, bytes.fromhex(stored.split("$")[0])), stored)


NOBODY = hash_password(secrets.token_hex(16))    # checked for unknown names, so they take as long as known ones


class Store:
    def __init__(self, folder: Path, keep_days: int = 365, max_bytes: int = 20 * 10**9) -> None:
        self.media = folder / "media"
        self.media.mkdir(parents=True, exist_ok=True)
        self.pictures = folder / "book"
        self.pictures.mkdir(exist_ok=True)
        self.path = folder / "portal.sqlite3"
        self.keep_days, self.max_bytes = keep_days, max_bytes
        self._local = threading.local()
        self.prepare()

    def prepare(self) -> None:
        """Make the tables, or bring those of an older version up to date."""
        with self.tx() as c:
            c.executescript(SCHEMA)
            have = {r["name"] for r in c.execute("PRAGMA table_info(viewers)")}
            for column, kind in VIEWER_COLUMNS.items():
                if column not in have:
                    c.execute(f"ALTER TABLE viewers ADD COLUMN {column} {kind}")
            c.execute("UPDATE viewers SET person=name WHERE person IS NULL")
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS viewers_person ON viewers(person)")
            if "hash" in {r["name"] for r in c.execute("PRAGMA table_info(invites)")}:
                c.execute("DROP TABLE invites")          # invite links, from before invites were a temporary login
            c.execute(INVITES)
            if "admin" not in {r["name"] for r in c.execute("PRAGMA table_info(invites)")}:
                c.execute("ALTER TABLE invites ADD COLUMN admin INTEGER NOT NULL DEFAULT 0")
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

    # ---- limits -----------------------------------------------------------------------------------------
    # Kept here, so that a restart doesn't forget them. Who it was (an address, a name) is only kept as a hash.
    def _who(self, what: str, who: str) -> str:
        return digest(f"{self.meta('portal_id')} {what} {who}")

    def full(self, what: str, who: str, limit: int, window: float) -> bool:
        return self.one("SELECT COUNT(*) n FROM tries WHERE who=? AND at > ?", self._who(what, who),
                        time.time() - window)["n"] >= limit

    def take(self, what: str, who: str, limit: int, window: float) -> int | None:
        """Count a try before it is made, so that many at the same moment can't pass together. None: the limit is
        reached. Returns what `give_back` needs when the try turns out fine."""
        who, now = self._who(what, who), time.time()
        with self.tx() as c:
            c.execute("DELETE FROM tries WHERE at < ?", (now - DAY,))        # also takes the write lock
            if c.execute("SELECT COUNT(*) n FROM tries WHERE who=? AND at > ?", (who, now - window)).fetchone()["n"] >= limit:
                return None
            return c.execute("INSERT INTO tries(who, at) VALUES (?,?)", (who, now)).lastrowid

    def give_back(self, *tries: int) -> None:
        with self.tx() as c:
            c.executemany("DELETE FROM tries WHERE id=?", [(t,) for t in tries])

    # ---- the station's key ------------------------------------------------------------------------------
    def new_station_key(self) -> str:
        """A new key for the home station. The one before it stops working at once."""
        key = secrets.token_urlsafe(32)
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO meta VALUES ('station_key', ?)", (digest(key),))
        return key

    def station_key_ok(self, key: str) -> bool:
        return hmac.compare_digest(digest(key), self.meta("station_key") or "none")

    # ---- invites ----------------------------------------------------------------------------------------
    def invite(self, person: str, now: float | None = None, admin: bool = False) -> tuple[str, str]:
        """A temporary login and password for `person`, who swaps both for their own when they first sign in.
        For somebody who has a login already, it is the way to a new password."""
        login = "guest-" + readable(6)
        password = "-".join(readable(4) for _ in range(4))
        stored = hash_password(password)
        with self.tx() as c:
            c.execute("DELETE FROM invites WHERE person=? OR expires < ?", (person, now or time.time()))
            c.execute("INSERT INTO invites VALUES (?,?,?,?,?)",
                      (login, person, stored, (now or time.time()) + INVITE_S, admin))
        return login, password

    def withdraw(self, person: str) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM invites WHERE person=?", (person,))

    def invited(self, login: str) -> sqlite3.Row | None:
        """The open invite with this temporary login: who it is for, and the username they have if they had one."""
        return self.one("""SELECT i.login, i.person, v.name FROM invites i LEFT JOIN viewers v ON v.person=i.person
                           WHERE i.login=? AND i.expires > ?""", login, time.time())

    def accept_invite(self, login: str, name: str, password: str) -> int | None:
        """Use up the invite and set the viewer's own username and password; signs them out everywhere else.
        Two-step login stays on if it was. None: no such invite. NameTaken: somebody else has that username."""
        stored = hash_password(password)
        try:
            with self.tx() as c:
                r = c.execute("DELETE FROM invites WHERE login=? AND expires > ? RETURNING person, admin",
                              (login, time.time())).fetchone()
                if r is None:
                    return None
                c.execute("""INSERT INTO viewers(name, password, created, person, admin) VALUES (?,?,?,?,?)
                             ON CONFLICT(person) DO UPDATE SET name=excluded.name, password=excluded.password,
                                                               admin=MAX(admin, excluded.admin)""",
                          (name, stored, time.time(), r["person"], r["admin"]))
                viewer = c.execute("SELECT id FROM viewers WHERE person=?", (r["person"],)).fetchone()["id"]
                c.execute("DELETE FROM sessions WHERE viewer=?", (viewer,))
                c.execute("DELETE FROM devices WHERE viewer=?", (viewer,))
        except sqlite3.IntegrityError:
            raise NameTaken from None
        return viewer

    # ---- signing in -------------------------------------------------------------------------------------
    def check_login(self, name: str, password: str) -> tuple[str, str] | None:
        """What this name and password open: ("viewer", id), ("invite", temporary login), or None."""
        r = self.one("SELECT 'viewer' kind, id ref, password FROM viewers WHERE name=?", name)
        if r is None:
            r = self.one("SELECT 'invite' kind, login ref, password FROM invites WHERE login=? AND expires > ?",
                         name, time.time())
            password = password.strip()         # it is copied out of a message
        ok = password_ok(password, r["password"] if r else NOBODY)
        return (r["kind"], str(r["ref"])) if r and ok else None

    def viewer_password_ok(self, viewer: int, password: str) -> bool:
        r = self.one("SELECT password FROM viewers WHERE id=?", viewer)
        return password_ok(password, r["password"] if r else NOBODY)

    def change_password(self, viewer: int, password: str, keep: str) -> None:
        """Signs out every device but this one (`keep`: its sign-in)."""
        stored = hash_password(password)
        with self.tx() as c:
            c.execute("UPDATE viewers SET password=? WHERE id=?", (stored, viewer))
            c.execute("DELETE FROM sessions WHERE viewer=? AND hash != ?", (viewer, digest(keep)))
            c.execute("DELETE FROM devices WHERE viewer=?", (viewer,))      # a lost device isn't known any more

    def start_step(self, kind: str, ref: str) -> str:
        """Remember for a few minutes that a password was right, while the next page of the sign-in is open."""
        token = secrets.token_urlsafe(32)
        with self.tx() as c:
            c.execute("DELETE FROM steps WHERE expires < ?", (time.time(),))
            c.execute("INSERT INTO steps VALUES (?,?,?,?)", (digest(token), kind, ref, time.time() + STEP_S))
        return token

    def step(self, token: str | None, kind: str) -> str | None:
        r = token and self.one("SELECT ref FROM steps WHERE hash=? AND kind=? AND expires > ?", digest(token), kind,
                               time.time())
        return r["ref"] if r else None

    def end_step(self, token: str) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM steps WHERE hash=?", (digest(token),))

    def sign_in(self, viewer: int) -> str:
        token = secrets.token_urlsafe(32)
        with self.tx() as c:
            c.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
            c.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(token), viewer, time.time() + SESSION_S))
        return token

    def signed_in(self, token: str | None) -> sqlite3.Row | None:
        """The viewer (id, name, person, admin, two_step), or None."""
        return self.one("""SELECT v.id, v.name, v.person, v.admin, v.totp IS NOT NULL two_step FROM sessions s JOIN viewers v ON v.id=s.viewer
                           WHERE s.hash=? AND s.expires > ?""", digest(token), time.time()) if token else None

    def renew(self, token: str) -> bool:
        """Start a sign-in's time again, at most once a day. True: the cookie needs the same."""
        with self.tx() as c:
            return c.execute("UPDATE sessions SET expires=? WHERE hash=? AND expires < ?",
                             (time.time() + SESSION_S, digest(token), time.time() + SESSION_S - DAY)).rowcount > 0

    def sign_out(self, token: str) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM sessions WHERE hash=?", (digest(token),))

    # ---- devices a viewer signed in on --------------------------------------------------------------------
    # Wrong passwords are counted per username, so that guessing from many addresses stops too. A device that signed
    # in as that viewer before has a count of its own, and other people's wrong tries don't hold it up. The mark
    # opens nothing: it only says which count a try belongs to.
    def remember_device(self, viewer: int) -> str:
        token, now = secrets.token_urlsafe(32), time.time()
        with self.tx() as c:
            c.execute("DELETE FROM devices WHERE expires < ?", (now,))
            c.execute("INSERT INTO devices VALUES (?,?,?)", (digest(token), viewer, now + DEVICE_S))
            c.execute("""DELETE FROM devices WHERE viewer=? AND hash NOT IN
                         (SELECT hash FROM devices WHERE viewer=? ORDER BY expires DESC, rowid DESC LIMIT ?)""",
                      (viewer, viewer, DEVICES))
        return token

    def known_device(self, token: str | None, name: str) -> str | None:
        """What to count this device's tries by, when it signed in before as the viewer with this username."""
        r = token and self.one("""SELECT d.hash FROM devices d JOIN viewers v ON v.id=d.viewer
                                  WHERE d.hash=? AND v.name=? AND d.expires > ?""", digest(token), name, time.time())
        return r["hash"] if r else None

    # ---- two-step login ---------------------------------------------------------------------------------
    def two_step(self, viewer: int) -> bool:
        return self.one("SELECT 1 FROM viewers WHERE id=? AND totp IS NOT NULL", viewer) is not None

    def new_totp(self, viewer: int) -> str:
        """A new secret for the authenticator app. It counts only once a code made with it was typed in."""
        secret = totp.new_secret()
        with self.tx() as c:
            c.execute("UPDATE viewers SET totp_new=? WHERE id=?", (secret, viewer))
        return secret

    def waiting_totp(self, viewer: int) -> str | None:
        r = self.one("SELECT totp_new FROM viewers WHERE id=?", viewer)
        return r and r["totp_new"]

    def turn_on_totp(self, viewer: int, code: str, keep: str) -> list[str] | None:
        """Turn two-step login on and sign out every device but this one (`keep`: its sign-in). Returns the recovery
        codes, which are shown only now, or None when the code is wrong."""
        secret = self.waiting_totp(viewer)
        step = secret and totp.matches(secret, code)
        if not step:
            return None
        codes = [f"{readable(5)}-{readable(5)}" for _ in range(RECOVERY_CODES)]
        with self.tx() as c:
            c.execute("UPDATE viewers SET totp=totp_new, totp_new=NULL, totp_last=? WHERE id=?", (step, viewer))
            c.execute("DELETE FROM recovery WHERE viewer=?", (viewer,))
            c.executemany("INSERT INTO recovery VALUES (?,?)", [(viewer, digest(x)) for x in codes])
            c.execute("DELETE FROM sessions WHERE viewer=? AND hash != ?", (viewer, digest(keep)))
        return codes

    def code_ok(self, viewer: int, code: str) -> bool:
        """A code from the app, or a recovery code. Each works once."""
        r = self.one("SELECT totp FROM viewers WHERE id=?", viewer)
        if not r or not r["totp"]:
            return False
        step = totp.matches(r["totp"], code)
        with self.tx() as c:
            if step:
                return c.execute("UPDATE viewers SET totp_last=? WHERE id=? AND totp_last < ?", (step, viewer, step)).rowcount > 0
            return c.execute("DELETE FROM recovery WHERE viewer=? AND hash=?",
                             (viewer, digest(code.strip().lower()))).rowcount > 0

    def turn_off_totp(self, viewer: int) -> None:
        with self.tx() as c:
            c.execute("UPDATE viewers SET totp=NULL, totp_new=NULL WHERE id=?", (viewer,))
            c.execute("DELETE FROM recovery WHERE viewer=?", (viewer,))

    # ---- for whoever runs the portal: viewers go by the name they were invited with -----------------------
    def viewer(self, person: str) -> int | None:
        r = self.one("SELECT id FROM viewers WHERE person=?", person)
        return r and r["id"]

    def people(self) -> list[sqlite3.Row]:
        return self.all("""SELECT person, name, admin, totp IS NOT NULL two_step,
                                  (SELECT COUNT(*) FROM sessions s WHERE s.viewer=v.id AND s.expires > unixepoch()) devices
                           FROM viewers v ORDER BY person""")

    def open_invites(self) -> list[sqlite3.Row]:
        return self.all("SELECT person, admin FROM invites WHERE expires > unixepoch() ORDER BY person")

    def is_admin(self, person: str) -> bool:
        """An admin, or invited as one."""
        return self.one("""SELECT 1 FROM viewers WHERE person=? AND admin UNION
                           SELECT 1 FROM invites WHERE person=? AND admin AND expires > unixepoch()""", person, person) is not None

    def make_admin(self, person: str) -> bool:
        with self.tx() as c:
            return c.execute("UPDATE viewers SET admin=1 WHERE person=?", (person,)).rowcount > 0

    def sign_out_everywhere(self, person: str) -> int:
        with self.tx() as c:
            c.execute("DELETE FROM devices WHERE viewer=(SELECT id FROM viewers WHERE person=?)", (person,))
            return c.execute("DELETE FROM sessions WHERE viewer=(SELECT id FROM viewers WHERE person=?)", (person,)).rowcount

    def remove_viewer(self, person: str) -> bool:
        with self.tx() as c:
            known = c.execute("DELETE FROM invites WHERE person=?", (person,)).rowcount
            return c.execute("DELETE FROM viewers WHERE person=?", (person,)).rowcount + known > 0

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
        """Room for one more upload: on the disk, and within the size limit once the oldest visits have gone."""
        if shutil.disk_usage(self.media).free <= MIN_FREE_BYTES:
            return False
        if self.used() > self.max_bytes:
            self.tidy()
        return self.used() <= self.max_bytes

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
        if old or by_size:
            self.drop_choices()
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
            c.execute("DELETE FROM book")
            c.execute("DELETE FROM extras")
            c.execute("INSERT OR REPLACE INTO meta VALUES ('book_from', ?)", (str(time.time()),))    # it starts empty too
        self.wipe()

    def wipe(self) -> None:
        for f in (*self.media.iterdir(), *self.pictures.iterdir()):
            f.unlink(missing_ok=True)

    # ---- the collection book ----------------------------------------------------------------------------
    # The station makes it, since it knows every visit and the birds still to find. Each bird has one picture, which
    # stays when its visit is past the age limit, but goes at once when somebody removes that visit.
    def book(self) -> tuple[str | None, list[dict[str, Any]]]:
        """The station's digest of the book, and its pages."""
        r = self.one("SELECT digest, pages FROM book")
        return (r["digest"], json.loads(r["pages"])) if r else (None, [])

    def picture(self, name: str) -> Path:
        if not VISIT_ID.fullmatch(name):
            raise ValueError("bad picture name")
        return self.pictures / f"{name}.jpg"

    def extras(self) -> dict[str, Any]:
        """What the station sends with the book: its site's name, the birds' cards, the species list, the weather, and
        the frames to choose a bird's picture from. Empty for an older station."""
        r = self.one("SELECT data FROM extras")
        return json.loads(r["data"]) if r else {}

    def choices(self) -> list[dict[str, Any]]:
        return self.extras().get("choices", [])

    def site(self, name: str) -> str:
        """The site's name: the one from PORTAL_NAME (`name`), or the station's while that is the default."""
        return name if name != DEFAULT_NAME else self.extras().get("site") or name

    def choose_picture(self, species: str, choice: dict[str, Any] | None) -> None:
        """Kept until the station collects it; only the last choice for a bird counts."""
        note = json.dumps({"species": species, "frame": choice and choice["frame"]})
        with self.tx() as c:
            c.execute("BEGIN IMMEDIATE")
            for r in c.execute("SELECT id, note FROM feedback WHERE kind='picture'").fetchall():
                if json.loads(r["note"])["species"] == species:
                    c.execute("DELETE FROM feedback WHERE id=?", (r["id"],))
            c.execute("INSERT INTO feedback(visit, kind, note, created) VALUES (?,'picture',?,?)",
                      (choice["visit"] if choice else "", note, time.time()))

    def chosen(self) -> dict[str, int | None]:
        """The choices the station hasn't collected yet: the frame per species, None for the station's own pick."""
        notes = [json.loads(r["note"]) for r in self.all("SELECT note FROM feedback WHERE kind='picture'")]
        return {n["species"]: n["frame"] for n in notes}

    def book_pictures(self) -> set[str]:
        return {b["picture"] for p in self.book()[1] for b in p["found"] if b["picture"]} | \
            {c["picture"] for c in self.choices()}

    def missing_pictures(self) -> list[str]:
        return sorted(n for n in self.book_pictures() if not self.picture(n).exists())

    def _without(self, pages: list[dict[str, Any]], visits: set[str]) -> str:
        for b in (b for p in pages for b in p["found"]):
            if b["visit"] in visits:
                b["picture"] = None
        return json.dumps(pages)

    @staticmethod
    def _prune_choices(c: sqlite3.Connection) -> None:
        """Frames are there to choose from only while their visit is."""
        if r := c.execute("SELECT data FROM extras").fetchone():
            data, there = json.loads(r["data"]), {v["id"] for v in c.execute("SELECT id FROM visits")}
            left = [x for x in data["choices"] if x["visit"] in there]
            if len(left) < len(data["choices"]):
                c.execute("UPDATE extras SET data=?", (json.dumps(data | {"choices": left}),))

    def put_book(self, digest: str, pages: list[dict[str, Any]], extras: dict[str, Any] | None = None) -> None:
        with self.tx() as c:
            c.execute("BEGIN IMMEDIATE")
            # Removed here, and the station hasn't heard yet.
            removed = {r["visit"] for r in c.execute("SELECT visit FROM feedback WHERE kind='remove'")}
            c.execute("INSERT OR REPLACE INTO book VALUES (1,?,?)", (digest, self._without(pages, removed)))
            c.execute("DELETE FROM extras")
            if extras:
                c.execute("INSERT INTO extras VALUES (1,?)", (json.dumps(extras),))
                self._prune_choices(c)
        self.drop_pictures()

    def unbook(self, visit: str) -> None:
        """Take the pictures of a removed visit out of the book. The station then sends the book without that visit."""
        with self.tx() as c:
            c.execute("BEGIN IMMEDIATE")
            if r := c.execute("SELECT pages FROM book").fetchone():
                c.execute("UPDATE book SET pages=?", (self._without(json.loads(r["pages"]), {visit}),))
            c.execute("DELETE FROM feedback WHERE kind='picture' AND visit=?", (visit,))
            self._prune_choices(c)
        self.drop_pictures()

    def drop_choices(self) -> None:
        with self.tx() as c:
            c.execute("BEGIN IMMEDIATE")
            self._prune_choices(c)
        self.drop_pictures()

    def drop_pictures(self) -> None:
        """Delete the picture files the book no longer shows."""
        shown = self.book_pictures()
        for f in self.pictures.iterdir():
            if f.name.split(".")[0] not in shown:
                f.unlink(missing_ok=True)

    # ---- backup -----------------------------------------------------------------------------------------
    def backup(self) -> bytes:
        """The logins, the station's key and what was removed here, as a small database. No visits, pictures,
        clips or collection book: the station has those. No sign-ins and open invites either, so an old copy brings none back."""
        with closing(sqlite3.connect(":memory:")) as copy:
            self.conn().backup(copy)
            for table in ("visits", "book", "extras", "feedback", "sessions", "steps", "invites", "tries", "devices"):
                copy.execute(f"DELETE FROM {table}")
            copy.execute("DELETE FROM meta WHERE key='portal_id'")   # restored, it is a new portal to the station
            copy.commit()
            copy.execute("VACUUM")
            return copy.serialize()

    def restore(self, data: bytes) -> int:
        """Put a backup in place of everything here. Returns how many logins it has. The station sees a new portal
        and sends the last 30 days again. What was removed since the backup stays removed."""
        with closing(sqlite3.connect(":memory:")) as copy:
            try:
                if not data.startswith(b"SQLite format 3\0"):
                    raise ValueError
                copy.deserialize(data)
                if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError
                n = copy.execute("SELECT COUNT(*) FROM viewers").fetchone()[0]
                copy.executemany("INSERT OR IGNORE INTO gone VALUES (?)", [(r["id"],) for r in self.all("SELECT id FROM gone")])
                copy.commit()
            except (sqlite3.Error, ValueError, OverflowError):
                raise ValueError("That isn't a backup of a portal") from None
            copy.backup(self.conn())
        self.prepare()
        self.wipe()
        return n
