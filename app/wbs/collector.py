"""Collect visits from the Vicohome MQTT bridge: snapshot, MP4 clip and the best frames.

Topics (from ha-vicohome-bridge):
  <base>/<serial>/last   newest visit record (JSON, retained)
  <base>/<serial>/today  today's summary incl. the 10 most recent visits with clip_url (JSON, retained)
  <base>/<serial>/image  newest snapshot (JPEG bytes, retained) - published just before `last`
Clips are fetched from Home Assistant's /local/... URL (the bridge keeps only the newest N there).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt
import requests

from . import feeders
from . import frames as framelib
from . import lens, secondlook
from .config import Settings
from .db import DB

LOG = logging.getLogger("unsub.collector")
# When to try each clip download, in seconds after the visit arrived. The gaps grow so a Home Assistant restart
# or reboot (the clip is served by Home Assistant) is waited out: the last try is 15 minutes in.
CLIP_RETRY_AT_S = (0, 10, 20, 40, 80, 160, 300, 480, 660, 900)
MAX_CLIP_ATTEMPTS = len(CLIP_RETRY_AT_S)
RECHECK_EVERY_S = 300        # check recent clips again this often...
RECHECK_WINDOW_S = 45 * 60   # ...for visits up to this old (the bridge re-saves for 30 minutes)...
RECHECK_MIN_AGE_S = 120      # ...once the first download had time to happen
NO_CLIP_GRACE_S = 30 * 60    # a visit without a clip waits this long for one, counted from its arrival here
# A bird that sits still barely changes the clip, so a quiet clip's best frame goes to OWL-ViT first. On real
# feeder clips it found the bird in every quiet clip that had one (0.36-0.76) and nothing in the empty ones.
STILL_BIRD_SCORE = 0.3
QUIET_RECHECK_DAYS = 7   # at start-up, unlabelled "nothing moved" visits this recent are looked at again
MAX_CLIP_BYTES = 200 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024     # the camera's are about 200 kB
# MQTT is input, not truth: a trace id becomes a folder name and a clip_url is appended to Home Assistant's address.
TRACE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
CLIP_URL = re.compile(r"/local(/[A-Za-z0-9_-]+)+\.mp4")


def valid_trace(trace_id: Any) -> bool:
    return isinstance(trace_id, str) and TRACE_ID.fullmatch(trace_id) is not None


def visit_dir(settings: Settings, trace_id: str, ts: float) -> Path:
    if not valid_trace(trace_id):
        raise ValueError(f"bad trace id {trace_id!r}")
    d = datetime.fromtimestamp(ts)
    return settings.image_dir / "visits" / d.strftime("%Y/%m/%d") / trace_id


def rel(settings: Settings, path: Path) -> str:
    return str(path.relative_to(settings.image_dir))


def save_capped(src, path: Path) -> None:
    """Write a download to path, giving up past MAX_CLIP_BYTES."""
    size = 0
    with open(path, "wb") as fh:
        while chunk := src.read(1 << 20):
            size += len(chunk)
            if size > MAX_CLIP_BYTES:
                raise RuntimeError(f"clip is over {MAX_CLIP_BYTES} bytes")
            fh.write(chunk)


def is_picture(data: bytes) -> bool:
    """A JPEG or PNG of a sensible size that Pillow can read. MQTT is input: whatever arrives on the image topic
    would otherwise be saved, served as a picture and handed to the models."""
    if not data or len(data) > MAX_SNAPSHOT_BYTES:
        return False
    try:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(data)) as img:
            if img.format not in ("JPEG", "PNG"):
                return False
            img.verify()
        return True
    except Exception:      # Pillow raises many kinds for a broken or oversized picture
        return False


def clip_due(v, now: float) -> bool:
    """True when the next clip download try for visit row v is due (see CLIP_RETRY_AT_S)."""
    attempts = v["attempts"]
    return attempts < MAX_CLIP_ATTEMPTS and now >= v["created"] + CLIP_RETRY_AT_S[attempts]


def record_from_recent(serial: str, r: dict[str, Any]) -> dict[str, Any] | None:
    if not valid_trace(r.get("trace_id")) or not r.get("time"):
        return None
    return {"trace_id": r["trace_id"], "serial": serial, "timestamp": datetime.fromisoformat(r["time"]).timestamp(),
            "time": r["time"], "bird": r.get("bird"), "confidence": r.get("confidence"),
            "clip_url": r.get("clip_url")}


class Collector:
    def __init__(self, settings: Settings, db: DB) -> None:
        self.s, self.db = settings, db
        self.latest_image: dict[str, tuple[bytes, float]] = {}
        self.latest_trace: dict[str, str] = {}
        self.stats = {"mqtt": "starting", "messages": 0, "clips": 0, "last_error": ""}
        self.wanted = feeders.wanted_list(settings.feeders)     # empty = every feeder
        self._refused: set[tuple[str, Any]] = set()             # said so in the log, once per feeder and name
        feeders.choose(db, self.wanted)
        self.stop = threading.Event()
        self.http = requests.Session()     # only fetches clips from Home Assistant (ha_url)
        # Passed on every clip GET (see clip_get): requests lets REQUESTS_CA_BUNDLE / CURL_CA_BUNDLE override a
        # Session's verify, but not one given to the request itself.
        self.ha_verify = settings.ha_ca_cert or True
        self.client = None
        self.on_connected = None        # callable() run after every (re)connect, e.g. HA discovery
        self.on_covered = None          # callable(trace_id) for an older visit found to have a covered lens
        self.detector = None            # OWL-ViT (detect.Detector), when enabled: overrules "nothing moved"

    def clip_get(self, clip_url: str) -> requests.Response:
        """GET a clip from Home Assistant (clip_url already checked against CLIP_URL), streamed, no redirects."""
        return self.http.get(f"{self.s.ha_url}{clip_url}", timeout=60, stream=True, allow_redirects=False,
                             verify=self.ha_verify)

    def still_animal(self, trace: str) -> dict[str, Any] | None:
        """OWL-ViT's bird or squirrel in the visit's best clip frame, if it is sure enough; None otherwise."""
        if self.detector is None:
            return None
        f = self.db.one("""SELECT path FROM frames WHERE trace_id=? AND kind='clip' AND rejected=0
                           ORDER BY score DESC LIMIT 1""", trace)
        if not f:
            return None
        try:
            from PIL import Image
            with Image.open(self.s.image_dir / f["path"]) as img:
                det = self.detector.owl(img.convert("RGB"))
        except Exception as err:   # no verdict: fall back to the motion score alone
            LOG.warning("Visit %s: OWL-ViT check failed: %s", trace, err)
            return None
        return det if det and det["score"] >= STILL_BIRD_SCORE else None

    # ---- MQTT -----------------------------------------------------------
    def start(self) -> None:
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.s.ha_id)   # with one id, a broker drops the older
        if self.s.mqtt_user:
            c.username_pw_set(self.s.mqtt_user, self.s.mqtt_password)
        c.on_connect = self._on_connect
        c.on_disconnect = lambda *a: self.stats.update(mqtt="disconnected")
        c.on_message = self._on_message
        c.reconnect_delay_set(1, 60)
        if self.s.ha_publish:
            c.will_set(f"{self.s.ha_topic}/status", "offline", qos=1, retain=True)
        self.client = c                 # before connecting: on_connect publishes through it
        c.connect_async(self.s.mqtt_host, self.s.mqtt_port, keepalive=60)
        c.loop_start()
        threading.Thread(target=self._worker, name="collector", daemon=True).start()

    def _on_connect(self, client, userdata, flags, reason, properties=None) -> None:
        if reason.is_failure:
            self.stats["mqtt"] = f"refused: {reason}"
            LOG.error("MQTT connect refused: %s", reason)
            return
        self.stats["mqtt"] = "connected"
        b = self.s.bridge_topic
        for sub in ("last", "today", "image"):
            client.subscribe(f"{b}/+/{sub}")
        client.subscribe(f"{self.s.ha_discovery_prefix}/status")
        LOG.info("MQTT connected, listening on %s/+/{last,today,image}", b)
        if self.on_connected:
            threading.Thread(target=self.on_connected, daemon=True).start()

    def _on_message(self, client, userdata, msg) -> None:
        self.stats["messages"] += 1
        try:
            if msg.topic == f"{self.s.ha_discovery_prefix}/status":
                if msg.payload == b"online" and self.on_connected:
                    LOG.info("Home Assistant came online: re-sending discovery")
                    threading.Thread(target=self.on_connected, daemon=True).start()
                return
            parts = msg.topic.split("/")
            serial, kind = parts[-2], parts[-1]
            if kind == "image":
                self.on_image(serial, msg.payload)
            elif kind == "last":
                self.on_last(serial, json.loads(msg.payload))
            elif kind == "today":
                self.on_today(serial, json.loads(msg.payload))
        except Exception:  # never let one bad message kill the MQTT thread
            LOG.exception("Bad message on %s", msg.topic)

    def publish(self, topic: str, payload, retain: bool) -> None:
        if self.client is not None:
            self.client.publish(topic, payload, qos=1, retain=retain)

    # ---- handlers (also called directly by tests) -------------------------
    def on_image(self, serial: str, data: bytes) -> None:
        if not is_picture(data):
            if data:      # an empty message only clears the retained one
                LOG.warning("Ignoring a snapshot that isn't a JPEG or PNG picture, or is over %d bytes", MAX_SNAPSHOT_BYTES)
            return
        self.latest_image[serial] = (data, time.time())
        trace = self.latest_trace.get(serial)
        if trace:
            self._attach_snapshot(serial, trace)

    def on_last(self, serial: str, rec: dict[str, Any]) -> None:
        if not rec.get("trace_id"):
            return
        if not valid_trace(rec["trace_id"]):
            LOG.warning("Ignoring a visit with a bad trace id: %r", rec["trace_id"])
            return
        if not feeders.accept(self.db, self.wanted, serial, rec.get("camera_name")):
            self.latest_image.pop(serial, None)
            name = feeders.clean_name(rec.get("camera_name"), serial)
            if (serial, name) not in self._refused:
                self._refused.add((serial, name))
                LOG.info("Not collecting the feeder %s: it isn't in UNSUB_FEEDERS", repr(name) if name else "without a name")
            return
        rec = {**rec, "serial": serial}
        if self.db.upsert_visit(rec):
            LOG.info("New visit %s at %s (Vicohome: %s)", rec["trace_id"], rec.get("time"), rec.get("bird"))
        self.latest_trace[serial] = rec["trace_id"]
        self._attach_snapshot(serial, rec["trace_id"])

    def on_today(self, serial: str, today: dict[str, Any]) -> None:
        if not feeders.accept(self.db, self.wanted, serial):
            return      # not this station's, or its name isn't known yet: the bridge sends this list again
        # "late" (ha-vicohome-bridge 0.5.1) has visits that turned up too late for the newest ten in "recent".
        for name in ("recent", "late"):
            for r in today.get(name) or []:
                rec = record_from_recent(serial, r)
                if rec and self.db.upsert_visit(rec):
                    LOG.info("Visit %s picked up from the %s list", rec["trace_id"], name)

    def _attach_snapshot(self, serial: str, trace_id: str) -> None:
        img = self.latest_image.get(serial)
        row = self.db.one("SELECT ts, snapshot FROM visits WHERE trace_id=?", trace_id)
        if not img or not row or row["snapshot"]:
            return
        data, received = img
        if time.time() - received > 300:
            return
        path = visit_dir(self.s, trace_id, row["ts"]) / "snapshot.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.db.set_visit(trace_id, snapshot=rel(self.s, path))
        self.db.add_frame(trace_id, "snapshot", rel(self.s, path), rel(self.s, path), None, None, None, None)

    # ---- clip + frames worker -----------------------------------------------
    def recheck_quiet(self, days: float = QUIET_RECHECK_DAYS) -> int:
        """Look again at unlabelled "nothing moved" visits of the last `days` days.

        Older versions could call a small bird moving inside the feeder quiet. A visit whose clip has a changed
        region big enough to be a bird loses its Empty suggestion and goes on to LM Studio and recognition.
        Returns how many changed."""
        rows = self.db.q("""SELECT v.trace_id, v.clip FROM visits v LEFT JOIN labels l ON l.trace_id=v.trace_id
                            WHERE v.quiet=1 AND l.trace_id IS NULL AND v.clip IS NOT NULL AND v.ts >= ?
                            ORDER BY v.ts DESC LIMIT 1000""", time.time() - days * 86400)
        moved = 0
        for v in rows:
            if self.stop.is_set():
                break
            clip = self.s.image_dir / v["clip"]
            if not clip.exists():
                continue
            try:
                blob = framelib.largest_blob(framelib.decode_small(clip))
            except Exception as err:
                LOG.warning("Visit %s: quiet recheck failed: %s", v["trace_id"], err)
                continue
            if blob < framelib.QUIET_BLOB:
                continue
            with self.db.tx() as c:
                c.execute("DELETE FROM suggestions WHERE trace_id=? AND source='motion'", (v["trace_id"],))
                c.execute("UPDATE visits SET quiet=0, status='frames', rec_at=NULL WHERE trace_id=?", (v["trace_id"],))
            moved += 1
        if rows:
            LOG.info("Quiet recheck: %d of %d \"nothing moved\" visit(s) had something moving; sent on to LM Studio",
                     moved, len(rows))
        return moved

    def seed_lens(self) -> None:
        """Learn each camera's usual view from the clips already here (once), and take the names off the visits among
        them where the lens was covered."""
        for trace in lens.seed(self.db, self.s.image_dir, framelib.decode_small, self.stop.is_set):
            if self.on_covered:
                self.on_covered(trace)

    def check_lens(self, trace: str, info: dict, learn: bool = True) -> None:
        v = self.db.one("SELECT serial, ts FROM visits WHERE trace_id=?", trace)
        try:
            self.db.set_visit(trace, lens=lens.check(self.db, v["serial"], info.get("lens"), learn=learn))
        except Exception:       # never lose a visit over this
            LOG.exception("Visit %s: lens check failed", trace)

    def _worker(self) -> None:
        last_recheck = 0.0
        try:
            self.seed_lens()
        except Exception:
            LOG.exception("Learning the cameras' usual view failed")
        try:
            self.recheck_quiet()
        except Exception:
            LOG.exception("Quiet recheck failed")
        while not self.stop.is_set():
            try:
                self.process_pending()
                if time.time() - last_recheck >= RECHECK_EVERY_S:
                    last_recheck = time.time()
                    self.refetch_recent(RECHECK_WINDOW_S / 3600, min_age_s=RECHECK_MIN_AGE_S)
            except Exception as err:
                self.stats["last_error"] = str(err)[:200]
                LOG.exception("Collector worker error")
            self.stop.wait(10)

    # ---- clips that grew after download ------------------------------------------------
    # The camera bridge may save a clip before the cloud has the whole video and replace it later, under the same
    # name (ha-vicohome-bridge 0.3.5 re-checks for 30 minutes). So recent clips are checked again, and on demand
    # ("Fetch clips again" on the Status page) any from the last hours.
    def refresh_clip(self, v) -> str:
        """Download the visit's clip again if Home Assistant now has a bigger one. Returns what happened:
        "grew", "same", "gone" (HA no longer has it) or "error: ..."."""
        trace = v["trace_id"]
        try:
            if not v["clip"] or not v["clip_url"] or not CLIP_URL.fullmatch(v["clip_url"]):
                return "same"
            clip = self.s.image_dir / v["clip"]
            r = self.clip_get(v["clip_url"])
            if r.status_code != 200:
                r.close()
                return "gone"
            have = v["clip_bytes"] or (clip.stat().st_size if clip.exists() else 0)
            offered = int(r.headers.get("Content-Length") or 0)
            # Clearly bigger only: an older download's size isn't recorded, and the cut file is a bit smaller.
            if offered and offered <= have * (1.0 if v["clip_bytes"] else 1.25):
                r.close()
                return "same"
            tmp = clip.with_suffix(".part")
            try:
                save_capped(r.raw, tmp)
                new_len = framelib.probe(tmp)[0]
                old_len = framelib.probe(clip)[0] + (v["clip_cut"] or 0) if clip.exists() else 0
                if new_len < old_len + 1:
                    return "same"
                size = tmp.stat().st_size
                tmp.replace(clip)
            finally:
                tmp.unlink(missing_ok=True)
            cut = framelib.trim_start(clip, self.s.clip_skip_s)
            self.db.set_visit(trace, clip_bytes=size, clip_cut=cut)
            if not self.db.one("SELECT 1 FROM labels WHERE trace_id=?", trace):
                self.repick_frames(trace, clip)   # a labelled visit keeps the frames a person chose
            LOG.info("Visit %s: clip grew to %.1f s, fetched again", trace, new_len)
            return "grew"
        except Exception as err:
            LOG.warning("Visit %s: fetching the clip again failed: %s", trace, err)
            return f"error: {str(err)[:120]}"

    def repick_frames(self, trace: str, clip) -> None:
        """New frames from the longer clip; the old clip frames are marked rejected (kept on disk, never used)."""
        info: dict = {}
        new_ids = [self.db.add_frame(trace, "clip", rel(self.s, f["path"]), rel(self.s, f["thumb"]), f["t"], f["score"],
                                     f["width"], f["height"], f.get("motion_box"))
                   for f in framelib.extract_best(clip, clip.parent, self.s.frames_per_visit, info)]
        with self.db.tx() as c:
            c.execute(f"UPDATE frames SET rejected=0 WHERE id IN ({','.join('?' * len(new_ids))})", new_ids)
            c.execute(f"""UPDATE frames SET rejected=1 WHERE trace_id=? AND kind='clip'
                          AND brief=0 AND id NOT IN ({','.join('?' * len(new_ids))})""", (trace, *new_ids))
        self.db.set_visit(trace, activity=info.get("activity"))
        self.check_lens(trace, info, learn=False)      # the shorter clip was already counted
        self.look_again(trace)

    def look_again(self, trace: str) -> None:
        """The clip is longer now. A visit that seemed empty gets its second look again (secondlook.py), and when that
        finds something new it goes back to the model, LM Studio and recognition, out of the filed ones."""
        v = self.db.one("SELECT quiet FROM visits WHERE trace_id=?", trace)
        model = self.db.one("SELECT species FROM suggestions WHERE trace_id=? AND source='model' ORDER BY id DESC", trace)
        known = {r["id"] for r in self.db.q("SELECT id FROM frames WHERE trace_id=? AND brief>0", trace)}
        self.db.set_visit(trace, looked=None)       # without an answer yet, the model's own turn does it
        if not (v["quiet"] or (model and model["species"] in (None, "Empty"))):
            return
        if secondlook.look(self.db, self.s.image_dir, trace) in {None, *known}:
            return
        with self.db.tx() as c:
            # Unless somebody confirmed it meanwhile. Looked at after it was recognised: Recognizer.run_once refreshes it.
            if not c.execute("""UPDATE visits SET quiet=0, status='frames', triage=NULL, looked=? WHERE trace_id=?
                                AND NOT EXISTS (SELECT 1 FROM labels l WHERE l.trace_id=visits.trace_id)""",
                             (time.time(), trace)).rowcount:
                return
            c.execute("DELETE FROM suggestions WHERE trace_id=? AND source='motion'", (trace,))
            # The model answers again once the new frames are embedded; when they all are, its answer stands.
            c.execute("""DELETE FROM suggestions WHERE trace_id=? AND source='model' AND EXISTS (
                         SELECT 1 FROM frames f LEFT JOIN embeddings e ON e.frame_id=f.id
                         WHERE f.trace_id=suggestions.trace_id AND f.rejected=0 AND e.frame_id IS NULL)""", (trace,))

    def refetch_recent(self, hours: float, min_age_s: float = 0) -> dict:
        """Check every visit with a clip from the last `hours` hours; returns counts per outcome."""
        now = time.time()
        rows = self.db.q("""SELECT * FROM visits WHERE clip IS NOT NULL AND clip_url IS NOT NULL AND ts >= ? AND ts <= ?
                            ORDER BY ts""", now - hours * 3600, now - min_age_s)
        counts: dict = {"checked": len(rows), "grew": 0, "same": 0, "gone": 0, "errors": 0}
        for v in rows:
            out = self.refresh_clip(v)
            counts["errors" if out.startswith("error") else out] += 1
        return counts

    def process_pending(self) -> None:
        now = time.time()
        rows = self.db.q("""SELECT * FROM visits WHERE status='new' AND attempts < ? AND ts < ?
                            ORDER BY ts DESC LIMIT 200""", MAX_CLIP_ATTEMPTS, now - 20)
        for v in rows:
            if v["clip_url"]:
                if clip_due(v, now):
                    self.fetch_clip(v)
            elif now - v["created"] > NO_CLIP_GRACE_S:
                # No clip ever appeared: keep the visit with just its snapshot.
                self.db.set_visit(v["trace_id"], status="frames" if v["snapshot"] else "failed",
                                  error=None if v["snapshot"] else "no clip and no snapshot")

    def fetch_clip(self, v) -> None:
        trace = v["trace_id"]
        try:
            out_dir = visit_dir(self.s, trace, v["ts"])
            clip = out_dir / "clip.mp4"
            if not clip.exists():
                if not CLIP_URL.fullmatch(v["clip_url"]):
                    raise RuntimeError(f"bad clip_url {v['clip_url']!r}")
                r = self.clip_get(v["clip_url"])
                if r.status_code != 200:
                    raise RuntimeError(f"clip HTTP {r.status_code}")
                out_dir.mkdir(parents=True, exist_ok=True)
                tmp = clip.with_suffix(".part")
                try:
                    save_capped(r.raw, tmp)
                    framelib.probe(tmp)   # only a real video becomes clip.mp4
                    size = tmp.stat().st_size
                    tmp.rename(clip)
                    self.db.set_visit(trace, clip_bytes=size)
                finally:
                    tmp.unlink(missing_ok=True)
            row = self.db.one("SELECT clip_cut FROM visits WHERE trace_id=?", trace)
            if row is None or row["clip_cut"] is None:   # cut the dark camera wake-up once, before picking frames
                try:
                    cut = framelib.trim_start(clip, self.s.clip_skip_s)
                except Exception as err:   # keep the uncut clip rather than lose the visit
                    LOG.warning("Visit %s: clip cut failed, kept uncut: %s", trace, err)
                    cut = 0.0
                self.db.set_visit(trace, clip_cut=cut)
            info: dict = {}
            for f in framelib.extract_best(clip, out_dir, self.s.frames_per_visit, info):
                self.db.add_frame(trace, "clip", rel(self.s, f["path"]), rel(self.s, f["thumb"]), f["t"],
                                  f["score"], f["width"], f["height"], f.get("motion_box"))
            self.check_lens(trace, info)       # before the status changes: recognition starts from there
            activity = info.get("activity", 1.0)
            quiet = framelib.is_quiet(info, self.s.quiet_activity)
            if quiet and (seen := self.still_animal(trace)):
                LOG.info("Visit %s: little movement (activity %.3f) but OWL-ViT sees a %s (%.2f)",
                         trace, activity, seen["label"], seen["score"])
                self.db.set_visit(trace, clip=rel(self.s, clip), status="frames", error=None, activity=activity)
            elif quiet and secondlook.look(self.db, self.s.image_dir, trace):
                self.db.set_visit(trace, clip=rel(self.s, clip), status="frames", error=None, activity=activity)
            elif quiet:
                # Nothing moved: skip LM Studio (and features until confirmed); suggest Empty for one-key review.
                self.db.add_suggestion(trace, None, "motion", "frame-picker", {
                    "bird_present": False, "species": "Empty", "confidence": 0.9,
                    "notes": f"nothing moved in the clip (activity {activity:.3f} < {self.s.quiet_activity}, "
                             f"largest change {info.get('blob', 0):.4f})"}, "")
                self.db.set_visit(trace, clip=rel(self.s, clip), status="prelabelled", error=None,
                                  activity=activity, quiet=1)
            else:
                self.db.set_visit(trace, clip=rel(self.s, clip), status="frames", error=None, activity=activity)
            self.stats["clips"] += 1
            LOG.info("Visit %s: clip saved, frames extracted", trace)
        except Exception as err:
            attempts = v["attempts"] + 1
            self.db.set_visit(trace, attempts=attempts, error=str(err)[:300],
                              status="failed" if attempts >= MAX_CLIP_ATTEMPTS and not v["snapshot"] else "new")
            if attempts >= MAX_CLIP_ATTEMPTS and v["snapshot"]:
                self.db.set_visit(trace, status="frames")
            LOG.warning("Visit %s: clip failed (%d/%d): %s", trace, attempts, MAX_CLIP_ATTEMPTS, err)
