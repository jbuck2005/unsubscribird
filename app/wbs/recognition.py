"""Live recognition: decide what each new visit was and publish it to Home Assistant over MQTT.

Decision per visit (thresholds in config):
  1. the active trained model, if it is confident enough (it only knows species with 3+ confirmed visits);
  2. otherwise the LM Studio suggestion (consensus over frames), if confident enough (covers new species);
  3. otherwise "Uncertain" (best guess kept as an attribute); such visits go to the top of the review queue.
A second species in the visit comes from the frames one by one (birds.py), as does the answer when the frames
together are Uncertain or Empty only because they show different things.
A visit whose lens was covered (lens.py) gets no species: a named bird becomes "Unknown bird", source "lens".
A visit is decided once the model has seen it AND LM Studio has (or `ha_wait_vlm_s` passed without it), or at once
when the model is at least `ha_model_instant` sure. A later LM Studio answer re-decides it (see refresh).
"""

from __future__ import annotations

import io
import json
import logging
import re
import threading
import time
from datetime import datetime
from typing import Any, Callable

from . import birds, feeders
from .config import Settings
from .db import ALSO, DB
from .prelabel import consensus
from .species import NON_BIRD, PRIVATE

LOG = logging.getLogger("unsub.recognition")
NON_BIRD_NAMES = {n for n, _, _ in NON_BIRD}
UNCERTAIN = "Uncertain"
GALLERY_DAYS = 7
# Timeline colours: each species gets the next colour in order of its first sighting of the day.
DOTS = ["🔵", "🟢", "🟠", "🟣", "🟡", "🔴", "🟤", "⚫", "⚪"]


def day_colours(species_oldest_first: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for sp in species_oldest_first:
        if sp == UNCERTAIN:
            out.setdefault(sp, "❔")
        elif sp not in out:
            out[sp] = DOTS[len([k for k in out if k != UNCERTAIN]) % len(DOTS)]
    return out
GALLERY_MAX = 12


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
FRESH_S = 15 * 60


def event_type(species: str) -> str:
    if species == UNCERTAIN:
        return "uncertain"
    if species == "Empty":
        return "empty"
    if species in NON_BIRD_NAMES and species != "Unknown bird":
        return "other_animal"
    return "bird"


def decide(model: dict | None, vlm: dict | None, model_min: float, vlm_min: float,
           model_classes: list[str] | None = None) -> dict[str, Any]:
    """model/vlm: {'species', 'confidence'} or None -> {'species', 'source', 'confidence', 'guess'}."""
    # The model can only answer with species it was trained on; if LM Studio is confident about one it has
    # never learned (e.g. the first cardinal), trust LM Studio rather than the model's forced choice.
    if (vlm and model_classes is not None and (vlm.get("confidence") or 0) >= vlm_min
            and vlm.get("species") not in model_classes):
        return {"species": vlm["species"], "source": "lmstudio", "confidence": vlm["confidence"], "guess": None}
    if model and (model.get("confidence") or 0) >= model_min:
        return {"species": model["species"], "source": "model", "confidence": model["confidence"], "guess": None}
    if vlm and (vlm.get("confidence") or 0) >= vlm_min:
        return {"species": vlm["species"], "source": "lmstudio", "confidence": vlm["confidence"], "guess": None}
    candidates = [c for c in (model, vlm) if c and c.get("species")]
    best = max(candidates, key=lambda c: c.get("confidence") or 0) if candidates else None
    return {"species": UNCERTAIN, "source": "uncertain", "confidence": (best or {}).get("confidence"),
            "guess": (best or {}).get("species")}


def nameless(d: dict[str, Any]) -> dict[str, Any]:
    """The decision for a visit seen through a covered lens: that something was there still counts, which species it was
    does not. Empty stays Empty, and Person stays Person so that the visit stays private."""
    if d["species"] in ("Empty", PRIVATE):
        return d
    out = {**d, "confidence": None, "guess": None, "also": [], "maybe": []}
    if event_type(d["species"]) == "bird":
        return {**out, "species": "Unknown bird", "source": "lens"}
    return {**out, "species": UNCERTAIN, "source": "uncertain"}


class Recognizer:
    def __init__(self, settings: Settings, db: DB, publish: Callable[[str, Any, bool], None],
                 canonical: Callable[[str | None], str | None] = lambda n: n) -> None:
        self.s, self.db, self.publish, self.canonical = settings, db, publish, canonical
        self.stop = threading.Event()
        self.stats: dict[str, Any] = {"published": 0, "last": None, "last_error": ""}
        self._gallery_sent: dict[str, str] = {}   # species slug -> trace id whose photo HA has
        self._sighting_types_sent: set[str] = set()
        self._feeder_sent: tuple[Any, float] = (None, 0.0)   # (what was quiet, when) last sent to HA
        self._feeders_sent: dict[int, str] | None = None     # feeder id -> name HA has; None = not sent yet

    # ---- topics / discovery ---------------------------------------------------------
    def t(self, sub: str) -> str:
        return f"{self.s.ha_topic}/{sub}"

    def discovery(self) -> list[tuple[str, dict]]:
        dev = {"identifiers": [self.s.ha_id], "name": self.s.site_name, "manufacturer": "jbuck2005",
               "model": "unsubscribird", "configuration_url": self.s.public_url}
        avail = {"availability_topic": self.t("status")}
        base = {"device": dev, **avail, "has_entity_name": True,
                "origin": {"name": "unsubscribird", "url": "https://github.com/jbuck2005/unsubscribird"}}
        p = self.s.ha_discovery_prefix

        def cfg(component, key, body):
            return (f"{p}/{component}/{self.s.ha_id}/{key}/config",
                    {**base, **body, "unique_id": f"{self.s.ha_id}_{key}",
                     "default_entity_id": f"{component}.{self.s.ha_id}_{key}"})

        return [
            cfg("sensor", "last_bird", {"name": "Last bird", "icon": "mdi:bird", "state_topic": self.t("last_bird"),
                                        "value_template": "{{ value_json.species }}",
                                        "json_attributes_topic": self.t("last_bird")}),
            cfg("sensor", "last_bird_confidence", {"name": "Last bird confidence", "icon": "mdi:percent",
                                                   "unit_of_measurement": "%", "state_topic": self.t("last_bird"),
                                                   "value_template": "{{ (value_json.confidence * 100) | round(0) }}"}),
            cfg("sensor", "last_visit", {"name": "Last visit", "icon": "mdi:eye", "state_topic": self.t("last_visit"),
                                         "value_template": "{{ value_json.species }}",
                                         "json_attributes_topic": self.t("last_visit")}),
            cfg("sensor", "species_today", {"name": "Species today", "icon": "mdi:format-list-bulleted",
                                            "state_topic": self.t("today"), "unit_of_measurement": "species",
                                            "value_template": "{{ value_json.species }}",
                                            "json_attributes_topic": self.t("today")}),
            cfg("sensor", "bird_visits_today", {"name": "Bird visits today", "icon": "mdi:counter",
                                                "state_topic": self.t("today"), "unit_of_measurement": "visits",
                                                "value_template": "{{ value_json.bird_visits }}"}),
            cfg("image", "last_bird_photo", {"name": "Last bird photo", "image_topic": self.t("image"),
                                             "content_type": "image/jpeg"}),
            cfg("event", "visit", {"name": "Visit", "state_topic": self.t("event"),
                                   "event_types": ["bird", "empty", "other_animal", "uncertain"]}),
            self.sighting_config(),
            cfg("binary_sensor", "feeder_quiet", {"name": "Feeder quiet", "icon": "mdi:bird", "device_class": "problem",
                                                  "state_topic": self.t("feeder"),
                                                  "value_template": "{{ 'ON' if value_json.quiet else 'OFF' }}",
                                                  "json_attributes_topic": self.t("feeder")}),
            cfg("sensor", "species_gallery", {"name": "Species gallery", "icon": "mdi:view-gallery",
                                              "state_topic": self.t("gallery"), "unit_of_measurement": "species",
                                              "value_template": "{{ value_json.count }}",
                                              "json_attributes_topic": self.t("gallery")}),
        ]

    # What each feeder gets of its own in Home Assistant, as a device beside the station's (more than one feeder only).
    FEEDER_ENTITIES = ("last_bird", "last_visit", "species_today", "bird_visits_today", "last_bird_photo", "feeder_quiet")
    FEEDER_STATES = ("last_bird", "last_visit", "today", "image", "feeder")

    def feeder_topic(self, feeder_id: int, sub: str) -> str:
        return self.t(f"feeders/{feeder_id}/{sub}")

    def feeder_discovery(self, feeder_id: int, name: str) -> list[tuple[str, dict]]:
        """The station's own entities again, reading one feeder's topics. The ids hold the feeder's number, so a
        new name never changes an entity id."""
        dev = {"identifiers": [f"{self.s.ha_id}_feeder_{feeder_id}"], "name": name, "manufacturer": "jbuck2005",
               "model": "unsubscribird feeder", "via_device": self.s.ha_id, "configuration_url": self.s.public_url}
        out = []
        for topic, body in self.discovery():
            component, key = topic.split("/")[-4], topic.split("/")[-2]
            if key not in self.FEEDER_ENTITIES:
                continue
            own = "quiet" if key == "feeder_quiet" else key
            body = {**body, "device": dev, "unique_id": f"{self.s.ha_id}_feeder_{feeder_id}_{own}",
                    "default_entity_id": f"{component}.{self.s.ha_id}_feeder_{feeder_id}_{own}"}
            if own == "quiet":
                body["name"] = "Quiet"
            for k in ("state_topic", "json_attributes_topic", "image_topic"):
                if k in body:
                    body[k] = self.feeder_topic(feeder_id, body[k].removeprefix(self.t("")))
            out.append((topic.replace(f"/{key}/config", f"/feeder_{feeder_id}_{own}/config"), body))
        return out

    def sync_feeders(self) -> list[dict[str, Any]]:
        """Tell Home Assistant about new, renamed and no longer used feeders. Returns the feeders in use (none with
        a single one)."""
        active = feeders.several(self.db)
        want = {f["id"]: f["name"] for f in active}
        sent = self._feeders_sent
        if want == sent:
            return active
        self._feeders_sent = want
        for f in active:
            if (sent or {}).get(f["id"]) == f["name"]:
                continue
            for topic, body in self.feeder_discovery(f["id"], f["name"]):
                self.publish(topic, json.dumps(body), True)
            if f["id"] not in (sent or {}):
                self._publish_last(f)
        rows = [r["id"] for r in self.db.q("SELECT id FROM feeders")]
        for fid in rows if len(rows) > 1 else []:
            if fid not in want and (sent is None or fid in sent):    # an empty retained message removes it
                for topic, _ in self.feeder_discovery(fid, ""):
                    self.publish(topic, "", True)
                for sub in self.FEEDER_STATES:
                    self.publish(self.feeder_topic(fid, sub), "", True)
        self._feeder_sent = (None, 0.0)      # the quiet check goes out again, to the feeders as they are now
        return active

    def sighting_types(self) -> list[str]:
        names = [r["name"] for r in self.db.q("SELECT name FROM species WHERE active=1 ORDER BY name")
                 if r["name"] not in ("Empty",)]
        extra = [r["s"] for r in self.db.q("SELECT DISTINCT rec_species s FROM visits WHERE rec_species IS NOT NULL")
                 if r["s"] not in names and r["s"] not in ("Empty", UNCERTAIN)]
        return names + sorted(extra)

    def sighting_config(self) -> tuple[str, dict]:
        """Event whose type is the SPECIES (for the logbook timeline). Only real sightings fire it, and it has
        no availability topic, so app restarts don't add 'became unavailable' lines."""
        dev = {"identifiers": [self.s.ha_id], "name": self.s.site_name}
        return (f"{self.s.ha_discovery_prefix}/event/{self.s.ha_id}/sighting/config",
                {"device": dev, "has_entity_name": True, "name": "Sighting", "icon": "mdi:binoculars",
                 "unique_id": f"{self.s.ha_id}_sighting", "default_entity_id": f"event.{self.s.ha_id}_sighting",
                 "state_topic": self.t("sighting"),
                 "event_types": self.sighting_types()})

    def species_image_config(self, name: str) -> tuple[str, dict]:
        topic, body = [c for c in self.discovery() if c[0].endswith("/last_bird_photo/config")][0]
        key = f"species_{slug(name)}"
        return (topic.replace("/last_bird_photo/", f"/{key}/"),
                {**body, "name": f"{name} photo", "unique_id": f"{self.s.ha_id}_{key}", "default_entity_id": f"image.{self.s.ha_id}_{slug(name)}_photo",
                 "image_topic": self.t(f"species/{slug(name)}/image")})

    def publish_discovery(self) -> None:
        for topic, body in self.discovery():
            self.publish(topic, json.dumps(body), True)
        self._feeders_sent = None
        self._gallery_sent = {}            # HA may have restarted: re-send species photos too
        self._sighting_types_sent = set(self.sighting_config()[1]["event_types"])
        self.publish(self.t("status"), "online", True)
        self.publish_today()

    # ---- deciding a visit -----------------------------------------------------------
    def decide_visit(self, trace_id: str) -> tuple[dict, dict | None, dict | None]:
        """The visit's species, with "also" (other species in it) and "maybe" (others only Review suggests)."""
        label = self.db.one("SELECT species, also FROM labels WHERE trace_id=?", trace_id)
        model, vlm = self.inputs(trace_id)
        if label:   # a person confirmed it: that wins
            return {"species": label["species"], "source": "confirmed", "confidence": 1.0, "guess": None,
                    "also": json.loads(label["also"] or "[]"), "maybe": []}, model, vlm
        v = self.db.one("SELECT quiet, lens FROM visits WHERE trace_id=?", trace_id)
        if v and v["quiet"]:   # nothing moved in the clip
            return {"species": "Empty", "source": "motion", "confidence": 0.9, "guess": None, "also": [],
                    "maybe": []}, model, vlm
        row = self.db.one("SELECT classes FROM models WHERE active=1")
        classes = json.loads(row["classes"]) if row else None
        d = decide(model, vlm, self.s.ha_model_confidence, self.s.ha_vlm_confidence, classes)
        rows = birds.evidence(self.db, trace_id, self.canonical)
        d = birds.add_others(d, birds.species_seen(rows, classes), birds.clear_animal(rows),
                             birds.brief_animal(rows))
        return (nameless(d) if v and v["lens"] else d), model, vlm

    def inputs(self, trace_id: str) -> tuple[dict | None, dict | None]:
        model = self.db.one("SELECT * FROM suggestions WHERE trace_id=? AND source='model' ORDER BY id DESC",
                            trace_id)
        active = {r["frame_id"] for r in self.db.q("SELECT id frame_id FROM frames WHERE trace_id=? AND rejected=0",
                                                   trace_id)}
        vlm_rows = [dict(r) for r in self.db.q("SELECT * FROM suggestions WHERE trace_id=? AND source='vlm'", trace_id)
                    if r["frame_id"] is None or r["frame_id"] in active]
        for r in vlm_rows:
            r["species"] = self.canonical(r["species"])
        vlm = consensus(vlm_rows)
        m = {"species": model["species"], "confidence": model["confidence"], "model": model["model"]} \
            if model and model["species"] else None      # no species: the model had no answer (train.whole_visit)
        return m, vlm

    def ready(self, v, has_model: bool) -> bool:
        embedded = self.db.one("""SELECT COUNT(*) n FROM frames f LEFT JOIN embeddings e ON e.frame_id=f.id
                                  WHERE f.trace_id=? AND f.rejected=0 AND e.frame_id IS NULL""", v["trace_id"])["n"] == 0
        model = self.db.one("SELECT confidence FROM suggestions WHERE trace_id=? AND source='model' ORDER BY id DESC",
                            v["trace_id"])
        model_done = (not has_model) or v["quiet"] or (embedded and model is not None)
        vlm_done = v["status"] == "prelabelled"
        waited = time.time() - v["created"] > self.s.ha_wait_vlm_s
        sure = bool(embedded and model and (model["confidence"] or 0) >= self.s.ha_model_instant)
        return model_done and (vlm_done or waited or sure)

    def run_once(self) -> int:
        has_model = self.db.one("SELECT 1 FROM models WHERE active=1") is not None
        rows = self.db.q("""SELECT * FROM visits WHERE rec_at IS NULL AND status IN ('frames','prelabelled')
                            AND ts > ? ORDER BY ts""", time.time() - self.s.ha_max_age_h * 3600)
        n = 0
        for v in rows:
            if self.ready(v, has_model):
                self.recognize(v)
                n += 1
        # A longer clip was looked at again after its visit was recognised (Collector.look_again): correct what is stored,
        # whatever its age, without announcing it a second time.
        for v in self.db.q("SELECT * FROM visits WHERE looked > rec_at AND status IN ('frames','prelabelled')"):
            if self.ready(v, has_model):
                self.db.set_visit(v["trace_id"], rec_at=time.time())
                self.refresh(v["trace_id"])
                n += 1
        return n

    def recognize(self, v) -> dict[str, Any]:
        d, model, vlm = self.decide_visit(v["trace_id"])
        self.db.set_visit(v["trace_id"], rec_species=d["species"], rec_source=d["source"],
                          rec_conf=d["confidence"], rec_guess=d["guess"], rec_also=json.dumps(d["also"]) if d["also"] else None,
                          rec_at=time.time())
        payload = self.payload(v, d, model, vlm)
        own = feeders.of_visit(self.db, v["serial"])     # the feeder's own sensors too, with more than one
        topics = [self.t] + ([lambda sub: self.feeder_topic(own["id"], sub)] if own else [])
        for t in topics:
            self.publish(t("last_visit"), json.dumps(payload), True)
        if event_type(d["species"]) == "bird" and d["species"] != "Unknown bird":
            frame = self.best_frame(v["trace_id"], d["species"])
            photo = (self.s.image_dir / frame["path"]).read_bytes() if frame else None
            for t in topics:
                self.publish(t("last_bird"), json.dumps(payload), True)
                if photo:
                    self.publish(t("image"), photo, True)
        self.publish_today()
        # The event goes out LAST so an automation reacting to it already sees the new photo and counts.
        # Only fresh visits fire it (a backlog after a restart must not trigger automations).
        if time.time() - v["ts"] < FRESH_S:
            self.publish(self.t("event"), json.dumps({"event_type": event_type(d["species"]),
                                                      **self.firsts(v, d["species"]), **payload}), False)
            if d["species"] not in ("Empty", UNCERTAIN):
                topic, cfg = self.sighting_config()
                if d["species"] not in self._sighting_types_sent:
                    self.publish(topic, json.dumps(cfg), True)          # new species: extend event_types first
                    self._sighting_types_sent = set(cfg["event_types"])
                self.publish(self.t("sighting"), json.dumps({"event_type": d["species"], **payload}), False)
        self.stats["published"] += 1
        self.stats["last"] = {"trace_id": v["trace_id"], **d}
        LOG.info("Visit %s recognised as %s (%s, %s)", v["trace_id"], d["species"], d["source"], d["confidence"])
        return d

    def refresh(self, trace_id: str | None = None, since_h: float | None = None) -> int:
        """Re-decide already published visits (after a label change or a new model) WITHOUT firing events,
        then re-publish the current Last visit / Last bird / today."""
        if trace_id:
            rows = self.db.q("SELECT * FROM visits WHERE trace_id=? AND rec_at IS NOT NULL", trace_id)
        else:
            rows = self.db.q("SELECT * FROM visits WHERE rec_at IS NOT NULL AND ts > ?",
                             time.time() - (since_h or self.s.ha_max_age_h) * 3600)
        for v in rows:
            d, _, _ = self.decide_visit(v["trace_id"])
            self.db.set_visit(v["trace_id"], rec_species=d["species"], rec_source=d["source"],
                              rec_conf=d["confidence"], rec_guess=d["guess"],
                              rec_also=json.dumps(d["also"]) if d["also"] else None)
        if rows:
            self.publish_current()
        return len(rows)

    def publish_current(self) -> None:
        self._publish_last()
        for f in feeders.several(self.db):
            self._publish_last(f)
        self.publish_today()

    def _publish_last(self, feeder: dict[str, Any] | None = None) -> None:
        """Last visit, Last bird and its photo: the station's, or one feeder's own."""
        def t(sub: str) -> str:
            return self.feeder_topic(feeder["id"], sub) if feeder else self.t(sub)
        only, args = (" AND serial=?", [feeder["serial"]]) if feeder else ("", [])
        last = self.db.one(f"SELECT * FROM visits WHERE rec_at IS NOT NULL{only} ORDER BY ts DESC LIMIT 1", *args)
        if last:
            d, model, vlm = self.decide_visit(last["trace_id"])
            self.publish(t("last_visit"), json.dumps(self.payload(last, d, model, vlm)), True)
        for v in self.db.q(f"SELECT * FROM visits WHERE rec_at IS NOT NULL{only} ORDER BY ts DESC LIMIT 200", *args):
            if event_type(v["rec_species"]) == "bird" and v["rec_species"] != "Unknown bird":
                d, model, vlm = self.decide_visit(v["trace_id"])
                self.publish(t("last_bird"), json.dumps(self.payload(v, d, model, vlm)), True)
                frame = self.best_frame(v["trace_id"], d["species"])
                if frame:
                    self.publish(t("image"), (self.s.image_dir / frame["path"]).read_bytes(), True)
                break

    def payload(self, v, d, model, vlm) -> dict[str, Any]:
        feeder = feeders.of_visit(self.db, v["serial"])      # only with more than one feeder
        return {"species": d["species"], "confidence": d["confidence"], "source": d["source"], "guess": d["guess"],
                "also": d.get("also", []), **({"feeder": feeder["name"]} if feeder else {}),
                "time": v["time"] or datetime.fromtimestamp(v["ts"]).astimezone().isoformat(),
                "trace_id": v["trace_id"], "review_url": f"{self.s.public_url}/admin?visit={v['trace_id']}",
                "model": model, "lmstudio": vlm and {k: vlm[k] for k in ("species", "confidence")},
                "lens_covered": bool(v["lens"]),
                "vicohome": v["vicohome_bird"]}

    def firsts(self, v, species: str) -> dict[str, bool]:
        """Is this the first visit of this species today / ever (by recognised result or confirmed label)?"""
        if event_type(species) != "bird" or species == "Unknown bird":
            return {"first_today": False, "first_ever": False}
        start = datetime.fromtimestamp(v["ts"]).astimezone().replace(hour=0, minute=0, second=0,
                                                                      microsecond=0).timestamp()
        earlier = f"""SELECT 1 FROM visits v LEFT JOIN labels l USING(trace_id)
                     WHERE v.trace_id != ? AND v.ts < ? AND v.ts >= ? AND (v.rec_species = ? OR l.species = ?
                       OR EXISTS (SELECT 1 FROM json_each(COALESCE({ALSO}, '[]')) WHERE value = ?)) LIMIT 1"""
        today = self.db.one(earlier, v["trace_id"], v["ts"], start, species, species, species) is None
        ever = today and self.db.one(earlier, v["trace_id"], v["ts"], 0, species, species, species) is None
        return {"first_today": today, "first_ever": ever}

    def species_frames(self, trace_id: str, species: str | None) -> tuple[set[int], set[int]]:
        """(frames that show `species`, frames that show something else) on a mixed visit: as a person marked them,
        or before that as the station recognised them."""
        lab = self.db.one("SELECT species, frame_ids, frame_species FROM labels WHERE trace_id=?", trace_id)
        if not lab and species:
            v = self.db.one("SELECT rec_species, rec_also FROM visits WHERE trace_id=?", trace_id)
            if not v or not v["rec_also"]:
                return set(), set()
            kinds = {v["rec_species"], *json.loads(v["rec_also"])}
            shows: dict[int, set[str]] = {}
            for r in birds.evidence(self.db, trace_id, self.canonical):
                if r["species"] in kinds and r["confidence"] >= birds.RULE.frame:
                    shows.setdefault(r["frame"], set()).add(r["species"])
            mine = {f for f, s in shows.items() if species in s}
            return mine, set(shows) - mine
        if not lab or not lab["frame_species"] or not species:
            return set(), set()
        fs = {int(k): s for k, s in json.loads(lab["frame_species"]).items()}
        ids = json.loads(lab["frame_ids"])
        mine = {i for i in ids if fs.get(i, lab["species"]) == species}
        return mine, {i for i in ids if i not in mine}

    def chosen_frame(self, species: str | None, trace_id: str | None = None):
        """The frame a person chose as `species`' picture (collection book, species card), if it is still kept;
        with `trace_id`, only when it belongs to that visit."""
        if not species:
            return None
        f = self.db.one("""SELECT f.* FROM species s JOIN frames f ON f.id=s.portrait_frame
                           WHERE s.name=? AND f.rejected=0""", species)
        if not f or (trace_id is not None and f["trace_id"] != trace_id):
            return None
        # Marked as another bird since it was chosen (a mixed visit): not this species' picture any more.
        return None if f["id"] in self.species_frames(f["trace_id"], species)[1] else f

    def best_frame(self, trace_id: str, species: str | None = None):
        """The visit's best frame; on a mixed visit, one that shows `species` (never another species' frame).
        The frame a person chose as the species' picture wins when it is from this visit."""
        chosen = self.chosen_frame(species, trace_id)
        if chosen:
            return chosen
        mine, others = self.species_frames(trace_id, species)
        rows = self.db.q("""SELECT * FROM frames WHERE trace_id=? AND rejected=0
                            ORDER BY (kind='clip') DESC, score DESC""", trace_id)
        return next((r for r in rows if r["id"] in mine), None) or \
            next((r for r in rows if r["id"] not in others), None) or (rows[0] if rows else None)

    def also_seen(self, start: float, end: float | None = None) -> list[tuple[Any, str]]:
        """(visit, species) for the other species in mixed visits (a person's, or the station's until then), oldest first."""
        rows = self.db.q(f"""SELECT v.*, {ALSO} also FROM visits v LEFT JOIN labels l USING(trace_id)
                            WHERE v.rec_at IS NOT NULL AND v.ts >= ? AND v.ts < ? AND {ALSO} IS NOT NULL
                              AND v.excluded=0 ORDER BY v.ts""", start, end or float("inf"))
        return [(r, s) for r in rows for s in json.loads(r["also"]) if s != r["rec_species"]]

    def counts_today(self, start: float, serial: str | None = None) -> dict[str, Any]:
        """The day's numbers since `start`, for every feeder together or the one with `serial`."""
        only, args = ("", []) if serial is None else ("AND serial=? ", [serial])
        rows = self.db.q("SELECT rec_species s, COUNT(*) n FROM visits WHERE rec_at IS NOT NULL AND ts >= ? "
                         f"{only}GROUP BY rec_species", start, *args)
        counts = {r["s"]: r["n"] for r in rows}
        bird_visits = sum(n for s, n in counts.items() if event_type(s) == "bird")   # visits, before mixed extras
        for r, s in self.also_seen(start):   # a squirrel on a chickadee visit was at the feeder too
            if serial is None or r["serial"] == serial:
                counts[s] = counts.get(s, 0) + 1
        birds = {s: n for s, n in counts.items() if event_type(s) == "bird" and s != "Unknown bird"}
        return {"species": len(birds), "bird_visits": bird_visits,
                "by_species": dict(sorted(birds.items(), key=lambda kv: -kv[1])),
                "empty": counts.get("Empty", 0), "uncertain": counts.get(UNCERTAIN, 0),
                "other_animals": sum(n for s, n in counts.items() if event_type(s) == "other_animal")}

    def today_summary(self) -> dict[str, Any]:
        start = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        recent = [{"time": r["time"] or datetime.fromtimestamp(r["ts"]).astimezone().isoformat(),
                   "species": r["rec_species"], "confidence": r["rec_conf"], "source": r["rec_source"],
                   "guess": r["rec_guess"], "trace_id": r["trace_id"], "clip_url": r["clip_url"]}
                  for r in self.db.q("""SELECT * FROM visits WHERE rec_at IS NOT NULL
                                        ORDER BY ts DESC LIMIT 10""")]
        return {**self.counts_today(start), **self.by_feeder(start),
                "recent": recent, "review_base": f"{self.s.public_url}/admin?visit=",
                "sightings": self.sightings(start)}

    def by_feeder(self, start: float) -> dict[str, Any]:
        """Bird visits per feeder since `start`; they add up to bird_visits. Nothing with a single feeder."""
        names = {f["serial"]: f["name"] for f in feeders.several(self.db)}
        if not names:
            return {}
        out = dict.fromkeys(names.values(), 0)
        for r in self.db.q("""SELECT serial, rec_species s, COUNT(*) n FROM visits WHERE rec_at IS NOT NULL AND ts >= ?
                              GROUP BY serial, rec_species""", start):
            if r["serial"] in names and event_type(r["s"]) == "bird":
                out[names[r["serial"]]] += r["n"]
        return {"by_feeder": out}

    def sightings(self, start: float) -> list[dict[str, Any]]:
        """Today's non-empty visits, newest first, each with its species' colour for the day."""
        rows = [(r, r["rec_species"]) for r in self.db.q("""SELECT * FROM visits WHERE rec_at IS NOT NULL AND ts >= ?
                                                             AND rec_species != 'Empty' ORDER BY ts""", start)]
        rows = sorted(rows + self.also_seen(start), key=lambda rs: rs[0]["ts"])   # stable: main species first
        colours = day_colours([s for _, s in rows])
        return [{"time": r["time"] or datetime.fromtimestamp(r["ts"]).astimezone().isoformat(),
                 "species": s, "dot": colours[s], "confidence": r["rec_conf"] if s == r["rec_species"] or r["rec_source"] != "confirmed" else 1.0,
                 "source": r["rec_source"], "guess": r["rec_guess"],
                 "trace_id": r["trace_id"], "clip_url": r["clip_url"]}
                for r, s in reversed(rows[-25:])]

    def publish_today(self) -> None:
        active = self.sync_feeders()
        self.publish(self.t("today"), json.dumps(self.today_summary()), True)
        start = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        for f in active:
            self.publish(self.feeder_topic(f["id"], "today"), json.dumps(self.counts_today(start, f["serial"])), True)
        try:
            self.publish_gallery()
        except Exception as err:   # the gallery is decoration: never break recognition over it
            LOG.warning("Species gallery failed: %s", err)

    # ---- species gallery ---------------------------------------------------------
    def gallery(self, now: float | None = None) -> list[dict[str, Any]]:
        """Species seen in the last GALLERY_DAYS days, newest first, with their latest visit."""
        now = now or time.time()
        today = datetime.fromtimestamp(now).astimezone().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        items: dict[str, dict[str, Any]] = {}
        rows = [(r, r["rec_species"]) for r in self.db.q("""SELECT * FROM visits WHERE rec_at IS NOT NULL AND ts >= ?
                                                             ORDER BY ts""", now - GALLERY_DAYS * 86400)]
        rows = sorted(rows + self.also_seen(now - GALLERY_DAYS * 86400), key=lambda rs: -rs[0]["ts"])
        for r, sp in rows:
            if event_type(sp) != "bird" or sp == "Unknown bird":
                continue
            it = items.setdefault(sp, {"name": sp, "slug": slug(sp), "image": f"image.{self.s.ha_id}_{slug(sp)}_photo",
                                       "last_seen": r["time"] or datetime.fromtimestamp(r["ts"]).astimezone().isoformat(),
                                       "trace_id": r["trace_id"], "today": 0, "week": 0})
            it["week"] += 1
            it["today"] += int(r["ts"] >= today)
        colours = {x["species"]: x["dot"] for x in self.sightings(today)}
        for it in items.values():
            it["dot"] = colours.get(it["name"], "")
        return list(items.values())[:GALLERY_MAX]

    def portrait(self, trace_id: str, species: str | None = None) -> bytes | None:
        """The bird crop (if detected) or the whole frame of a visit's best frame (or the frame a person chose for
        the species), as a ~640 px JPEG."""
        from PIL import Image
        from .detect import square_crop_box
        mine, others = self.species_frames(trace_id, species)
        rows = self.db.q("""SELECT f.id, f.path, d.x1, d.y1, d.x2, d.y2 FROM frames f
                            LEFT JOIN detections d ON d.frame_id=f.id WHERE f.trace_id=? AND f.rejected=0
                            ORDER BY (d.frame_id IS NOT NULL) DESC, (f.kind='clip') DESC, f.score DESC""", trace_id)
        # The frame a person chose for this species; on a mixed visit, a frame marked as this species, else one
        # not marked as another species.
        chosen = self.chosen_frame(species, trace_id)
        f = next((r for r in rows if chosen and r["id"] == chosen["id"]), None) or next((r for r in rows if r["id"] in mine), None) or next((r for r in rows if r["id"] not in others), None) \
            or (rows[0] if rows else None)
        if not f:
            return None
        img = Image.open(self.s.image_dir / f["path"]).convert("RGB")
        # Two species in the frame: the box of the one asked for, which may not be the frame's main one.
        own = self.db.one("""SELECT x1, y1, x2, y2 FROM frame_birds b WHERE frame_id=? AND n>0 AND species=? AND NOT EXISTS
                             (SELECT 1 FROM frame_birds m WHERE m.frame_id=b.frame_id AND m.n=0 AND m.species=b.species)
                             ORDER BY confidence DESC""", f["id"], species)
        box = own or f
        if box["x1"] is not None:
            img = img.crop(square_crop_box([box["x1"], box["y1"], box["x2"], box["y2"]], *img.size, margin=0.6))
        img.thumbnail((640, 640))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        return buf.getvalue()

    def publish_gallery(self) -> None:
        items = self.gallery()
        for it in items:
            if self._gallery_sent.get(it["slug"]) == it["trace_id"]:
                continue
            if it["slug"] not in self._gallery_sent:
                topic, body = self.species_image_config(it["name"])
                self.publish(topic, json.dumps(body), True)
            photo = self.portrait(it["trace_id"], it["name"])
            if photo:
                self.publish(self.t(f"species/{it['slug']}/image"), photo, True)
            self._gallery_sent[it["slug"]] = it["trace_id"]
        self.publish(self.t("gallery"), json.dumps({"count": len(items), "days": GALLERY_DAYS, "species": items}), True)

    # ---- loop ----------------------------------------------------------------------
    def start(self) -> None:
        threading.Thread(target=self._loop, name="recognition", daemon=True).start()

    def publish_feeder(self, now: float | None = None) -> dict[str, Any]:
        """The quiet-feeder check (patterns.feeders_quiet), sent to HA when it changes or every hour: the station's
        sensor, and each feeder's own when there are several."""
        from .patterns import feeders_quiet
        now = now or time.time()
        state = feeders_quiet(self.db, self.s.feeder_quiet_h, now)
        each = state.get("feeders", [])
        key = (state["quiet"], tuple((f["id"], f["quiet"]) for f in each))
        if key != self._feeder_sent[0] or now - self._feeder_sent[1] >= 3600:
            for f in each:
                self.publish(self.feeder_topic(f["id"], "feeder"),
                             json.dumps({k: x for k, x in f.items() if k not in ("id", "name")}), True)
            # The feeders' own numbers are on their own sensors; this one names the quiet ones.
            self.publish(self.t("feeder"), json.dumps({k: x for k, x in state.items() if k != "feeders"}), True)
            self._feeder_sent = (key, now)
        return state

    def _loop(self) -> None:
        last_day = None
        last_feeder = 0.0
        while not self.stop.is_set():
            try:
                self.run_once()
                if time.time() - last_feeder >= 300:
                    self.publish_feeder()
                    last_feeder = time.time()
                day = datetime.now().date()
                if day != last_day:        # midnight: reset "today" in HA
                    self.publish_today()
                    last_day = day
            except Exception as err:
                self.stats["last_error"] = str(err)[:200]
                LOG.exception("Recognition error")
            self.stop.wait(10)
