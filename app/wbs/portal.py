"""Sends named visits to a viewing portal on a rented server (portal/ in the repository). Off unless UNSUB_PORTAL_URL
and UNSUB_PORTAL_KEY are set.

The station always makes the connection; the portal has no way in here. What goes out is what the kids' page shows
(main.public_where), and of that only the date and time, the species, the feeder's name when there are several, one picture
and the clip, under a random id. The picture is re-saved and the clip copied without its metadata, and without sound unless UNSUB_PORTAL_SOUND is
on: people talk near feeders. Camera ids, serial numbers and Vicohome's guesses stay here.

The collection book goes too: each bird's first day, its number of visits and one picture, for this year and earlier
ones, so also of visits from before the portal was there. A visit removed on the portal doesn't count in it.

A corrected bird or a longer clip is sent again, and a visit that is excluded or relabelled Empty is taken off the
portal. In return the station collects "Wrong bird?" (it goes to Review's Flagged queue) and which visits were removed.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import secrets
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

from . import feeders
from .db import ALSO

LOG = logging.getLogger("unsub.portal")
EVERY_S = 60
MAX_WAIT_S = 900             # between tries while the portal can't be reached
BATCH = 20                   # visits per pass, so feedback is collected in between
FIRST_DAYS = 30              # how far back a new portal is filled
PHOTO_EDGE = 1280
FITS = re.compile(r"[^\x00-\x1f<>]{1,80}")      # the names a portal takes
HOME = ("localhost", "127.0.0.1", "::1")


class Unreachable(Exception):
    """The portal didn't answer, or not as a portal does: try the same again later."""


class Portal:
    def __init__(self, settings, db, best_frame: Callable, where: Callable[[], str], pages: Callable,
                 portrait: Callable) -> None:
        self.s, self.db, self.best_frame, self.where = settings, db, best_frame, where
        self.pages, self.portrait = pages, portrait
        self.drawn: dict[tuple, str] = {}        # (visit, species, frame): the name of its picture in the book
        self.undrawn: set[str] = set()
        self.refused: set[str] = set()           # books and pictures the portal won't take
        self.stop = threading.Event()
        self.http = requests.Session()
        self.max_clip = 0
        self.stats: dict[str, Any] = {"state": "starting", "sent": 0, "waiting": 0}

    @property
    def problem(self) -> str | None:
        """Why the settings can't be used, or None."""
        url = urlsplit(self.s.portal_url)
        if not self.s.portal_key:
            return "UNSUB_PORTAL_KEY isn't set"
        if url.scheme != "https" and not (url.scheme == "http" and url.hostname in HOME):
            return "UNSUB_PORTAL_URL must start with https://"
        return None

    # ---- talking to it ----------------------------------------------------------------------------------
    def call(self, method: str, path: str, ok: tuple[int, ...] = (200,), kind: str | None = None,
             **kw) -> requests.Response:
        headers = {"Authorization": f"Bearer {self.s.portal_key}", "Accept": "application/json",
                   "User-Agent": "un-subscribird"} | ({"Content-Type": kind} if kind else {})
        try:
            r = self.http.request(method, f"{self.s.portal_url}/api/station/{path}", timeout=(10, 120),
                                  allow_redirects=False, headers=headers, **kw)
        except requests.RequestException as err:
            raise Unreachable(type(err).__name__) from None      # the full text holds the address
        if r.status_code not in ok:
            raise Unreachable({401: "the portal refused the key", 403: "the portal's firewall refused it",
                               507: "the portal's disk is almost full"}.get(r.status_code, f"HTTP {r.status_code}"))
        return r

    def answer(self, r: requests.Response, key: str) -> Any:
        try:
            return r.json()[key]
        except (ValueError, KeyError, TypeError):
            raise Unreachable("that address isn't a portal") from None

    def hello(self) -> None:
        r = self.call("GET", "hello")
        portal, self.max_clip = str(self.answer(r, "portal")), int(self.answer(r, "max_clip"))
        with self.db.tx() as c:      # another portal, or a new one at the same address, has none of what was sent
            c.execute("DELETE FROM portal_visits WHERE portal != ? AND state != 'removed'", (portal,))
            c.execute("UPDATE portal_visits SET portal=? WHERE portal != ?", (portal, portal))
        self.portal = portal
        about = r.json()
        self.book, self.book_from = about.get("book"), about.get("book_from") or 0     # no book: an older portal

    # ---- what should be there ---------------------------------------------------------------------------
    def wanted(self, now: float | None = None) -> dict[str, dict[str, Any]]:
        """Every visit the portal should show, by trace id, with a digest that changes when it must be sent again."""
        names = {f["serial"]: f["name"] for f in feeders.several(self.db)}
        rows = self.db.q(f"""SELECT v.*, COALESCE(l.species, v.rec_species) shown, {ALSO} also FROM visits v
                             LEFT JOIN labels l USING(trace_id)
                             WHERE (v.ts >= ? OR v.trace_id IN (SELECT trace_id FROM portal_visits WHERE state='sent'))
                               AND {self.where()} ORDER BY v.ts DESC""", (now or time.time()) - FIRST_DAYS * 86400)
        out = {}
        for r in rows:
            mystery = r["shown"] in ("Uncertain", "Unknown bird")
            when = datetime.fromtimestamp(r["ts"])
            frame = self.best_frame(r["trace_id"], None if mystery else r["shown"])
            visit = {"ts": round(r["ts"]), "day": when.strftime("%Y-%m-%d"), "time": when.strftime("%H:%M"),
                     "species": "Mystery bird" if mystery else r["shown"],
                     "also": [s for s in json.loads(r["also"] or "[]") if s != r["shown"]][:10],
                     "feeder": names.get(r["serial"])}
            photo, clip = frame and frame["path"], r["clip"]
            mark = [visit, photo, clip and [r["clip_bytes"], r["clip_cut"]], self.s.portal_sound]
            out[r["trace_id"]] = {"visit": visit, "photo": photo, "clip": clip,
                                  "digest": hashlib.sha256(json.dumps(mark).encode()).hexdigest()}
        return out

    def photo(self, src: Path | io.BytesIO) -> bytes:
        from PIL import Image
        with Image.open(src) as img:
            img = img.convert("RGB")
            img.thumbnail((PHOTO_EDGE, PHOTO_EDGE))
            out = io.BytesIO()
            Image.frombytes("RGB", img.size, img.tobytes()).save(out, "JPEG", quality=85)    # pixels only
            return out.getvalue()

    def clip(self, src: Path, dst: Path) -> None:
        sound = ["-map", "0:a?"] if self.s.portal_sound else []
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(src), "-map", "0:v:0", *sound, "-c", "copy",
                        "-map_metadata", "-1", "-map_chapters", "-1", "-fflags", "+bitexact", "-movflags", "+faststart",
                        str(dst)], capture_output=True, timeout=120, check=True)

    def send(self, trace: str, w: dict[str, Any]) -> str:
        """Upload one visit: files first, then the visit, which makes them show. Returns its new state."""
        row = self.db.one("SELECT id FROM portal_visits WHERE trace_id=?", trace)
        pid = row["id"] if row else secrets.token_hex(16)
        with self.db.tx() as c:      # before the upload: a try that broke off uses the same id next time
            c.execute("INSERT OR IGNORE INTO portal_visits(trace_id, id, portal, digest, state) VALUES (?,?,?,'','new')",
                      (trace, pid, self.portal))
        # 410: somebody removed it there, or it is past the portal's age limit. The others: it won't take this one
        # file or visit, which mustn't hold up the rest.
        ok = (200, 410, 413, 415, 422)
        files = []
        with tempfile.TemporaryDirectory() as tmp:
            try:
                if w["photo"]:
                    files.append(("jpg", "image/jpeg", self.photo(self.s.image_dir / w["photo"])))
            except OSError as err:
                LOG.warning("Visit %s: no picture for the portal: %s", trace, err)
            if w["clip"]:
                small = Path(tmp) / "clip.mp4"
                try:
                    self.clip(self.s.image_dir / w["clip"], small)
                    if small.stat().st_size <= self.max_clip:
                        files.append(("mp4", "video/mp4", small))
                except (OSError, subprocess.SubprocessError) as err:
                    LOG.warning("Visit %s: no clip for the portal: %s", trace, type(err).__name__)
            state = "sent"
            for ext, kind, data in files:
                with (io.BytesIO(data) if isinstance(data, bytes) else open(data, "rb")) as fh:
                    if self.call("PUT", f"visits/{pid}/{ext}", ok, kind, data=fh).status_code == 410:
                        state = "removed"
                        break
        if state == "sent":
            code = self.call("PUT", f"visits/{pid}", ok, json=w["visit"]).status_code
            state = {200: "sent", 410: "removed"}.get(code, "refused")
            if state == "refused":
                LOG.warning("Visit %s: the portal refused it (HTTP %d); not tried again unless it changes", trace, code)
        with self.db.tx() as c:
            c.execute("UPDATE portal_visits SET digest=?, state=? WHERE trace_id=?", (w["digest"], state, trace))
        return state

    def make_book(self) -> tuple[list[dict[str, Any]], dict[str, tuple[str, str]]]:
        """The collection book as the portal takes it, and which visit and species each of its pictures shows."""
        known = {r["trace_id"]: r for r in self.db.q("SELECT * FROM portal_visits")}
        pages, pictures, drawn = [], {}, {}
        for p in self.pages(self.book_from, {t for t, r in known.items() if r["state"] == "removed"}):
            if p["feeder"] and not FITS.fullmatch(p["feeder"]):
                continue
            found = []
            for b in p["found"]:
                if not FITS.fullmatch(b["species"]):
                    continue
                trace = b["trace"]
                frame = self.best_frame(trace, b["species"])
                key = (trace, b["species"], frame and frame["id"])
                name = self.drawn.get(key)
                if not name and (jpeg := self.draw(trace, b["species"])):
                    name = hashlib.sha256(jpeg).hexdigest()[:32]
                if name:
                    drawn[key], pictures[name] = name, (trace, b["species"])
                sent = known.get(trace)
                found.append({"species": b["species"], "first": datetime.fromtimestamp(b["first"]).strftime("%Y-%m-%d"),
                              "visits": b["visits"], "picture": name,
                              "visit": sent["id"] if sent and sent["state"] == "sent" else None})
            pages.append({"year": p["year"], "feeder": p["feeder"], "found": found,
                          "to_find": [n for n in p["to_find"] if FITS.fullmatch(n)]})
        self.drawn = drawn
        return pages, pictures

    def draw(self, trace: str, species: str) -> bytes | None:
        try:
            return self.portrait(trace, species)
        except (OSError, ValueError) as err:
            if trace not in self.undrawn:        # tried again each time, said once
                self.undrawn.add(trace)
                LOG.warning("Visit %s: no picture for the collection book: %s", trace, type(err).__name__)
            return None

    def send_book(self) -> None:
        """Bring the portal's collection book up to date: the pages when they changed, then the pictures it lacks."""
        if not isinstance(self.book, dict):
            return
        pages, pictures = self.make_book()
        digest = hashlib.sha256(json.dumps(pages).encode()).hexdigest()
        if digest in self.refused:
            return
        missing = self.book.get("missing") or []
        if self.book.get("digest") != digest:
            r = self.call("PUT", "book", (200, 413, 422), json={"digest": digest, "pages": pages})
            if r.status_code != 200:
                self.refused.add(digest)
                LOG.warning("The portal refused the collection book (HTTP %d); not tried again unless it changes", r.status_code)
                return
            missing = self.answer(r, "missing")
        for name in missing:
            if self.stop.is_set():
                return
            if name in pictures and name not in self.refused and (jpeg := self.draw(*pictures[name])):
                # 404: the visit was removed there in the meantime
                code = self.call("PUT", f"book/{name}", (200, 404, 413, 415), "image/jpeg",
                                 data=io.BytesIO(self.photo(io.BytesIO(jpeg)))).status_code
                if code in (413, 415):
                    self.refused.add(name)

    def collect(self) -> None:
        """What viewers said. "Wrong bird?" flags the visit for Review; a removed one is never sent again."""
        items = self.answer(self.call("GET", "feedback"), "feedback")
        # One that doesn't fit is skipped: it mustn't stop the visits.
        items = [f for f in items if isinstance(f, dict) and type(f.get("id")) is int] if isinstance(items, list) else []
        for f in items:
            r = self.db.one("SELECT trace_id FROM portal_visits WHERE id=?", str(f.get("visit")))
            if r and f.get("kind") == "wrong":
                note = " ".join(str(f.get("note") or "").split())[:80]
                self.db.set_visit(r["trace_id"], flagged=time.time(), flag_note=note or None)
            elif r and f.get("kind") == "remove":
                with self.db.tx() as c:
                    c.execute("UPDATE portal_visits SET state='removed' WHERE trace_id=?", (r["trace_id"],))
        if items:
            self.call("POST", "feedback/seen", json={"ids": [f["id"] for f in items]})

    def run_once(self) -> bool:
        """One pass. True when there is more to send right away."""
        self.hello()
        self.collect()
        wanted = self.wanted()
        known = {r["trace_id"]: r for r in self.db.q("SELECT * FROM portal_visits")}
        for trace, r in known.items():
            if trace not in wanted and r["state"] != "removed":      # excluded, or Empty after all
                self.call("DELETE", f"visits/{r['id']}")
                with self.db.tx() as c:
                    c.execute("DELETE FROM portal_visits WHERE trace_id=?", (trace,))
        due = [t for t, w in wanted.items()
               if t not in known or (known[t]["state"] != "removed" and known[t]["digest"] != w["digest"])]
        for i, trace in enumerate(due[:BATCH]):
            if self.stop.is_set():
                return False
            self.stats.update(state="sending", waiting=len(due) - i)
            self.send(trace, wanted[trace])
        if len(due) <= BATCH:
            self.send_book()
        self.stats.update(state="connected", waiting=max(0, len(due) - BATCH),
                          sent=self.db.one("SELECT COUNT(*) n FROM portal_visits WHERE state='sent'")["n"])
        return len(due) > BATCH

    def start(self) -> None:
        if not self.s.portal_url:
            return
        if self.problem:
            self.stats["state"] = f"off: {self.problem}"
            LOG.error("The portal is off: %s", self.problem)
            return
        threading.Thread(target=self._loop, name="portal", daemon=True).start()

    def _loop(self) -> None:
        wait, said = EVERY_S, None
        while not self.stop.is_set():
            try:
                wait = 0 if self.run_once() else EVERY_S
                if said:
                    LOG.info("The portal works again")
                said = None
            except Exception as err:
                why = str(err) if isinstance(err, Unreachable) else "an error here, see the log"
                self.stats["state"] = f"waiting: {why}"
                wait = min(MAX_WAIT_S, max(EVERY_S, wait * 2))
                if why != said:
                    LOG.warning("The portal: %s. Visits wait here and are sent later.", why,
                                exc_info=not isinstance(err, Unreachable))
                said = why
            self.stop.wait(wait)
