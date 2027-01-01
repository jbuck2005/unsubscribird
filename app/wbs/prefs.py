"""Long-term preferences, edited on the Settings page and saved in the database.

A saved value beats the stack's .env, which beats the default in config.py. Saved values live in /data, so they
survive redeploys and are in the nightly backup. Secrets and addresses the app needs to start stay in .env.
"""

from __future__ import annotations

import json
import time
import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Pref:
    key: str                      # attribute on Settings
    group: str
    label: str
    help: str
    kind: str                     # float, int, bool, str, choice
    min: float | None = None
    max: float | None = None
    choices: tuple[tuple[str, str], ...] = ()
    unit: str = ""
    pattern: str = ""             # str only: a regular expression the whole value must match


ENTITY_ID = r"[a-z0-9_]+\.[a-z0-9_]+"   # a Home Assistant entity id: domain.object_id


PREFS = (
    Pref("site_name", "Kids' page", "Site name",
         "Shown on every page. Home Assistant's device name follows at the next app restart.", "str"),
    Pref("kids_sort", "Kids' page", "Clip order", "Used on devices where nobody has picked an order.", "choice",
         choices=(("new", "Newest first"), ("old", "Oldest first"), ("bird", "By bird"))),
    Pref("theme_default", "Kids' page", "Light or dark",
         "For all pages. Auto follows the sun. The ☀️/🌙 button still overrides it on a device.", "choice",
         choices=(("auto", "Auto (sunrise to sunset)"), ("light", "Always light"), ("dark", "Always dark"))),
    Pref("public_footage", "Kids' page", "Shown without a login",
         "Recognised: a visit's clip and pictures show as soon as the station names a bird from the species list, "
         "before anyone has looked. Confirmed: only visits you have labelled. Login: nothing, the kids' page asks "
         "for the password too (Home Assistant's pictures of the latest bird then need it as well).", "choice",
         choices=(("recognised", "Recognised visits"), ("confirmed", "Confirmed visits only"),
                  ("login", "Nothing (login for every page)"))),
    Pref("clip_skip_s", "Clips and frames", "Cut from the start of each clip",
         "Removes the camera's dark wake-up, at the first keyframe at or after this time (keyframes are 2 s apart). "
         "New clips only: clips already cut stay as they are. 0 = no cut.", "float", 0, 10, unit="s"),
    Pref("empty_clip_days", "Clips and frames", "Delete Empty clips after",
         "Clips of visits you confirmed as Empty or Person, or that were filed as Empty, are deleted this many days after "
         "the visit (checked hourly). "
         "Their frames and labels stay, so training isn't affected. Excluded visits are kept. 0 = keep forever.",
         "int", 0, 3650, unit="days"),
    Pref("empty_auto_file", "Clips and frames", "File sure Empty visits",
         "Visits where nothing moved (or LM Studio saw nothing), the detector boxed nothing and the trained model "
         "agrees skip To review and go to Filed Empty. They count as Empty but don't train unless you confirm them. "
         "Their clips are deleted like confirmed Empty ones. Off = every visit goes to To review.", "bool"),
    Pref("empty_review_per_day", "Clips and frames", "Empty visits to review per day",
         "Each morning this many of the previous day's filed Empty visits, spread over the times of day, come "
         "back to To review as training negatives. 0 = none.", "int", 0, 50),
    Pref("frames_per_visit", "Clips and frames", "Frames kept per visit", "New visits only.", "int", 1, 6),
    Pref("prelabel_paused", "Clips and frames", "Pause AI pre-labels",
         "Stops using LM Studio, to free the GPU. Clips, recognition and the kids' page keep working. New visits "
         "wait and catch up when you resume, within about 2 minutes.", "bool"),
    Pref("prelabel_frames", "Clips and frames", "Frames sent to LM Studio", "Per visit, best frames first.", "int", 1, 6),
    Pref("quiet_activity", "Clips and frames", "Quiet clip threshold",
         "Clips with less movement than this, and no moving region the size of a bird, are suggested as Empty "
         "and skip LM Studio.", "float", 0, 1),
    Pref("ha_model_confidence", "Recognition", "Trust the model from",
         "Below this the local model's answer isn't reported as certain.", "float", 0, 1),
    Pref("ha_vlm_confidence", "Recognition", "Trust LM Studio from",
         "For species the model doesn't know yet.", "float", 0, 1),
    Pref("ha_wait_vlm_s", "Recognition", "Wait for LM Studio", "Then decide without it.", "int", 0, 86400, unit="s"),
    Pref("ha_model_instant", "Recognition", "Don't wait when the model is",
         "At least this sure, Home Assistant hears at once instead of after LM Studio. Its later answer still "
         "corrects the visit. 1 = always wait.", "float", 0, 1),
    Pref("auto_confirm", "Review", "Confirm sure visits automatically",
         "Visits where the trained model is sure, LM Studio or BioCLIP names the same species, and the detector boxed an animal, skip "
         "To review and go to Auto-confirmed. They count as that species but don't train unless you confirm them, and "
         "\"Confirmed visits only\" (Shown without a login) doesn't include them. Off = every visit goes to To review.",
         "bool"),
    Pref("auto_confirm_min", "Review", "When the model is at least",
         "This sure. Lower confirms more visits, with more mistakes. Raising it sends visits below it back to To review.",
         "float", 0.75, 1),
    Pref("auto_confirm_review_per_day", "Review", "Spot checks per day",
         "Each morning this many of the previous day's auto-confirmed visits, the least sure ones first, come back to "
         "To review, so you can see how often it is right. 0 = none.", "int", 0, 50),
    Pref("ha_max_age_h", "Recognition", "Ignore visits older than",
         "Older visits aren't sent to Home Assistant.", "float", 1, 168, unit="h"),
    Pref("auto_train", "Training", "Retrain automatically", "Activates the new model only if it isn't worse.", "bool"),
    Pref("auto_train_days", "Training", "Retrain every",
         "Days since the last model was trained (by hand or automatically). 1 = every night.", "int", 1, 60,
         unit=" days"),
    Pref("auto_train_hour", "Training", "Retrain at", "Hour of the day, 0-23.", "int", 0, 23, unit=":00"),
    Pref("auto_train_min_new", "Training", "New labels needed", "Skip the retrain with fewer than this.", "int", 1, 1000),
    Pref("temp_sensor", "Patterns", "Temperature sensor",
         "A Home Assistant sensor or weather entity, e.g. sensor.outdoor_temperature, sampled every 10 minutes "
         "for the Patterns page. Empty = off. With Docker it also needs UNSUB_HA_TOKEN.", "str",
         pattern=ENTITY_ID),
    Pref("feeder_quiet_h", "Patterns", "Feeder quiet after",
         "No birds for this long, when those hours are usually busy, turns on Home Assistant's Feeder quiet "
         "sensor (maybe empty). 0 = off.", "float", 0, 24, unit=" h"),
    Pref("ebird_location", "eBird", "Location name",
         "Its name in your eBird account (My eBird, Manage My Locations); eBird offers to match it on import.", "str"),
    Pref("ebird_state", "eBird", "Province or state", "eBird's code, 1 to 3 letters: ON, QC, NY...", "str"),
    Pref("ebird_country", "eBird", "Country", "Two letters: CA, US...", "str"),
    Pref("ebird_protocol", "eBird", "Protocol",
         "Stationary: a complete, timed count from the first visit to the last. Incidental: just the birds seen.",
         "choice", choices=(("stationary", "Stationary"), ("incidental", "Incidental"))),
    Pref("region", "Location", "Region", "Told to LM Studio, to help it pick likely species.", "str"),
    Pref("sun_lat", "Location", "Latitude", "For sunrise and sunset, and eBird. Pages only get it to the nearest 2 degrees.", "float", -90, 90),
    Pref("sun_lon", "Location", "Longitude", "West is negative. Pages only get it to the nearest 2 degrees.", "float", -180, 180),
)
BY_KEY = {p.key: p for p in PREFS}


def clean(p: Pref, value: Any) -> Any:
    """The value in its proper type, or ValueError with a message a person can act on."""
    if p.kind == "bool":
        if isinstance(value, bool):
            return value
        raise ValueError(f"{p.label}: must be on or off")
    if p.kind == "choice":
        if value in [c[0] for c in p.choices]:
            return value
        raise ValueError(f"{p.label}: not one of the choices")
    if p.kind == "str":
        text = str(value).strip()
        if not text or len(text) > 200:
            raise ValueError(f"{p.label}: must be 1-200 characters")
        if p.pattern and not re.fullmatch(p.pattern, text):
            raise ValueError(f"{p.label}: not in the expected form")
        return text
    try:
        if isinstance(value, bool):
            raise ValueError
        number = float(value)
        if number != number or number in (float("inf"), float("-inf")):
            raise ValueError
        if p.kind == "int":
            if number != int(number):
                raise ValueError
            number = int(number)
    except (TypeError, ValueError):
        raise ValueError(f"{p.label}: must be a {'whole ' if p.kind == 'int' else ''}number") from None
    if (p.min is not None and number < p.min) or (p.max is not None and number > p.max):
        raise ValueError(f"{p.label}: must be from {p.min:g} to {p.max:g}")
    return number


class Prefs:
    def __init__(self, settings, db) -> None:
        self.s, self.db = settings, db
        self.defaults = {p.key: getattr(settings, p.key) for p in PREFS}   # .env or config.py, before any saved value
        self.load()

    def saved(self) -> dict[str, Any]:
        return {r["key"]: json.loads(r["value"]) for r in self.db.q("SELECT key, value FROM prefs")}

    def load(self) -> None:
        saved = self.saved()
        for p in PREFS:
            value = self.defaults[p.key]
            if p.key in saved:
                try:
                    value = clean(p, saved[p.key])
                except ValueError:       # e.g. the allowed range changed: fall back rather than fail to start
                    pass
            setattr(self.s, p.key, value)

    def describe(self) -> list[dict[str, Any]]:
        saved = self.saved()
        return [{"key": p.key, "group": p.group, "label": p.label, "help": p.help, "kind": p.kind, "min": p.min,
                 "max": p.max, "unit": p.unit, "choices": [list(c) for c in p.choices],
                 "value": getattr(self.s, p.key), "default": self.defaults[p.key], "saved": p.key in saved}
                for p in PREFS]

    def save(self, changes: dict[str, Any]) -> None:
        """All or nothing. None or the default value clears the saved value, so a later default applies."""
        unknown = [k for k in changes if k not in BY_KEY]
        if unknown:
            raise ValueError(f"Not a setting: {unknown[0]}")
        cleaned = {k: None if v is None else clean(BY_KEY[k], v) for k, v in changes.items()}
        with self.db.tx() as c:
            for key, value in cleaned.items():
                if value is None or value == self.defaults[key]:
                    c.execute("DELETE FROM prefs WHERE key=?", (key,))
                else:
                    c.execute("""INSERT INTO prefs(key, value, updated) VALUES (?,?,?)
                                 ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=excluded.updated""",
                              (key, json.dumps(value), time.time()))
        self.load()
