"""Sends named visits to a viewing portal on a rented server (portal/ in the repository). Off unless UNSUB_PORTAL_URL
and UNSUB_PORTAL_KEY are set.

The station always makes the connection; the portal has no way in here. What goes out is what the kids' page shows
(main.public_where), and of that only the date and time, the species, the feeder's name when there are several, one picture
and the clip, under a random id. The picture is re-saved and the clip copied without its metadata, and without sound unless UNSUB_PORTAL_SOUND is
on: people talk near feeders. Camera ids, serial numbers and Vicohome's guesses stay here.

The collection book goes too: each bird's first day, its number of visits and one picture, for this year and earlier
ones, so also of visits from before the portal was there. A visit removed on the portal doesn't count in it. With it go
the birds' cards, the species list, the site's name, the outdoor temperature if there is one, and small copies of the
other kept frames of visits that are on the portal, so that a viewer can choose a bird's picture there.

A corrected bird or a longer clip is sent again, and a visit that is excluded or relabelled Empty is taken off the
portal. In return the station collects "Wrong bird?" (it goes to Review's Flagged queue), which visits a viewer flagged for
removal (gone from the portal at once, and first in Review), and chosen pictures.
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
SMALL_EDGE = 480
PICTURES = 100               # of the book per pass, so that new visits don't wait for them
FITS = re.compile(r"[^\x00-\x1f<>]{1,80}")      # the names a portal takes
CARD = ("today", "week", "year", "all_time", "days_this_year", "streak", "busiest_hour", "most_at_once", "rank", "ranked")
HOME = ("localhost", "127.0.0.1", "::1")


class Unreachable(Exception):
    """The portal didn't answer, or not as a portal does: try the same again later."""


class Portal:
    def __init__(self, settings, db, best_frame: Callable, where: Callable[[], str], site) -> None:
        self.s, self.db, self.best_frame, self.where = settings, db, best_frame, where
        self.site = site                         # what the station's own pages show (main.ForPortal)
        self.cards: tuple[Any, list] = (None, [])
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

    def photo(self, src: Path | io.BytesIO, edge: int = PHOTO_EDGE) -> bytes:
        from PIL import Image
        with Image.open(src) as img:
            img = img.convert("RGB")
            img.thumbnail((edge, edge))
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

    def make_book(self) -> tuple[dict[str, Any], dict[str, Callable[[], bytes | None]]]:
        """The collection book, and what goes with it, as the portal takes them; and how to draw each picture in it."""
        known = {r["trace_id"]: r for r in self.db.q("SELECT * FROM portal_visits")}
        without = {t for t, r in known.items() if r["state"] == "removed"}
        pages, pictures = self.make_pages(known, without)
        if not self.book.get("extras"):          # an older portal
            return {"pages": pages}, pictures
        # The numbers on the cards change with the visits, which the pages count, and with the day.
        key = json.dumps([pages, datetime.now().strftime("%Y-%m-%d")])
        if self.cards[0] != key:
            self.cards = key, [self.card(c) for c in self.site.cards(self.book_from, without)
                               if FITS.fullmatch(c["species"]) and (not c["feeder"] or FITS.fullmatch(c["feeder"]))]
        choices = []
        for c in self.site.choices({t for t, r in known.items() if r["state"] == "sent"}):
            if not FITS.fullmatch(c["species"]):
                continue
            name = hashlib.sha256(f"{self.portal} {c['frame']} {c['t']} {c['score']}".encode()).hexdigest()[:32]
            pictures.setdefault(name, lambda c=c: self.small(c["trace"], c["path"]))
            choices.append({"species": c["species"], "visit": known[c["trace"]]["id"], "frame": c["frame"], "picture": name})
        site, w = " ".join(self.s.site_name.split())[:80], self.site.weather()
        return {"pages": pages, "extras": {
            "site": site if FITS.fullmatch(site) else None, "cards": self.cards[1], "choices": choices,
            "species": [{"name": s["name"], "scientific": s["scientific"][:80], "season": s["season"],
                         "season_text": s["season_text"]} for s in self.site.species() if FITS.fullmatch(s["name"])],
            "weather": w and {"temp": w["temp"], "unit": w["unit"][:8], "ts": w["ts"]}}}, pictures

    def card(self, c: dict[str, Any]) -> dict[str, Any]:
        first = c["first_seen"] and datetime.fromtimestamp(c["first_seen"]).strftime("%Y-%m-%d")
        return {k: c[k] for k in CARD} | {"species": c["species"], "feeder": c["feeder"], "first": first,
                                          "scientific": c["scientific"][:80], "note": c["note"][:500],
                                          "facts": [f[:300] for f in c["facts"]][:10], "links": c["about"]}

    def make_pages(self, known: dict[str, Any], without: set[str]) -> tuple[list[dict[str, Any]], dict[str, Callable]]:
        pages, pictures, drawn = [], {}, {}
        for p in self.site.pages(self.book_from, without):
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
                    drawn[key], pictures[name] = name, lambda t=trace, s=b["species"]: self.draw(t, s)
                sent = known.get(trace)
                found.append({"species": b["species"], "first": datetime.fromtimestamp(b["first"]).strftime("%Y-%m-%d"),
                              "visits": b["visits"], "picture": name, "chosen": b["pick"],
                              "visit": sent["id"] if sent and sent["state"] == "sent" else None})
            pages.append({"year": p["year"], "feeder": p["feeder"], "found": found,
                          "to_find": [n for n in p["to_find"] if FITS.fullmatch(n)]})
        self.drawn = drawn
        return pages, pictures

    def draw(self, trace: str, species: str) -> bytes | None:
        try:
            return self.site.portrait(trace, species)
        except (OSError, ValueError) as err:
            return self.no_picture(trace, err)

    def small(self, trace: str, path: str) -> bytes | None:
        try:
            return self.photo(self.s.image_dir / path, SMALL_EDGE)
        except (OSError, ValueError) as err:
            return self.no_picture(trace, err)

    def no_picture(self, trace: str, err: Exception) -> None:
        if trace not in self.undrawn:        # tried again each time, said once
            self.undrawn.add(trace)
            LOG.warning("Visit %s: no picture for the collection book: %s", trace, type(err).__name__)

    def send_book(self) -> bool:
        """Bring the portal's collection book up to date: the pages when they changed, then the pictures it lacks.
        True when there are more of those."""
        if not isinstance(self.book, dict):
            return False
        book, pictures = self.make_book()
        digest = hashlib.sha256(json.dumps(book).encode()).hexdigest()
        if digest in self.refused:
            return False
        missing = self.book.get("missing") or []
        if self.book.get("digest") != digest:
            r = self.call("PUT", "book", (200, 413, 422), json={"digest": digest} | book)
            if r.status_code != 200:
                self.refused.add(digest)
                LOG.warning("The portal refused the collection book (HTTP %d); not tried again unless it changes", r.status_code)
                return False
            missing = self.answer(r, "missing")
        there = set(missing)
        due = [n for n in pictures if n in there and n not in self.refused]      # the stickers' own pictures come first
        for name in due[:PICTURES]:
            if self.stop.is_set():
                return False
            if jpeg := pictures[name]():
                # 404: the visit was removed there in the meantime
                code = self.call("PUT", f"book/{name}", (200, 404, 413, 415), "image/jpeg",
                                 data=io.BytesIO(self.photo(io.BytesIO(jpeg)))).status_code
                if code in (413, 415):
                    self.refused.add(name)
            else:
                self.refused.add(name)      # its file is gone
        return len(due) > PICTURES

    def collect(self) -> None:
        """What viewers said. "Wrong bird?" flags the visit for Review. One flagged for removal is off the portal
        already; it stays off this site's public pages too, until someone decides in Review."""
        items = self.answer(self.call("GET", "feedback"), "feedback")
        # One that doesn't fit is skipped: it mustn't stop the visits.
        items = [f for f in items if isinstance(f, dict) and type(f.get("id")) is int] if isinstance(items, list) else []
        for f in items:
            r = self.db.one("SELECT trace_id FROM portal_visits WHERE id=?", str(f.get("visit")))
            if f.get("kind") == "picture":
                self.choose(r and r["trace_id"], f.get("note"))
            elif r and f.get("kind") == "wrong":
                note = " ".join(str(f.get("note") or "").split())[:80]
                self.db.set_visit(r["trace_id"], flagged=time.time(), flag_note=note or None)
            elif r and f.get("kind") == "remove":
                with self.db.tx() as c:
                    c.execute("UPDATE portal_visits SET state='removed' WHERE trace_id=?", (r["trace_id"],))
                    c.execute("UPDATE visits SET removal=?, removal_note=? WHERE trace_id=? AND withheld=0",
                              (time.time(), " ".join(str(f.get("note") or "").split())[:200] or None, r["trace_id"]))
        if items:
            self.call("POST", "feedback/seen", json={"ids": [f["id"] for f in items]})

    def put_back(self, trace: str) -> None:
        """Send a visit again that a viewer had removed. The portal never takes the old id again, so it gets a new one.
        "sent" with no digest: sent again whatever its age."""
        with self.db.tx() as c:
            c.execute("UPDATE portal_visits SET id=?, state='sent', digest='' WHERE trace_id=? AND state='removed'",
                      (secrets.token_hex(16), trace))

    def choose(self, trace: str | None, note: Any) -> None:
        """A viewer chose a bird's picture: a frame of a visit that is there, or none for the station's own pick."""
        try:
            what = json.loads(note)
            species, frame = str(what["species"]), what["frame"]
        except (ValueError, KeyError, TypeError):
            return
        if not self.db.one("SELECT 1 FROM species WHERE name=?", species):
            return
        if frame is None or (type(frame) is int and trace and
                             self.db.one("SELECT 1 FROM frames WHERE id=? AND trace_id=?", frame, trace)):
            self.site.choose(species, frame)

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
        more = len(due) > BATCH or self.send_book()
        self.stats.update(state="connected", waiting=max(0, len(due) - BATCH),
                          sent=self.db.one("SELECT COUNT(*) n FROM portal_visits WHERE state='sent'")["n"])
        return more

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
