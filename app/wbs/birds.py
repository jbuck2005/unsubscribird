"""More than one species in a visit: what each frame shows, on its own.

The visit's answer (recognition.decide) is one species for the whole clip, from the average over its frames, so a
second species was outvoted and a person had to add it by hand. Here every animal in every frame counts by itself:
the trained model's name for it (frame_birds, written by train.name_each) and LM Studio's answer for that frame.

The same bird at a bad angle easily looks like a relative for one frame, so there are two levels (Rule):
- seen in two frames: it counts ("also"), and names a visit whose frames together say Uncertain or Empty;
- clear in one frame, with a detector box: only suggested in Review ("maybe"), since these are wrong too often to count.

A frame where nothing was boxed may be empty. The model has to pick one of the species it learned, so one that hasn't
learned Empty names a bird there all the same: evidence() leaves such answers out (nothing_there).
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable

from .prelabel import named

NEVER = ("Empty", "Uncertain", "Unknown bird", "Other animal")


@dataclass(frozen=True)
class Rule:
    two: float = 0.75       # the model this sure in two frames: the species counts
    one: float = 0.995      # this sure in one frame, where the detector boxed an animal: suggested
    vlm: float = 0.8        # LM Studio at least this sure, to count at all
    vlm_new: int = 2        # frames LM Studio must name a species in that the model hasn't learned: suggested
    change: float = 0.0035  # a second look's frame with this share of the picture changed shows something, whatever...
    empty: float = 0.9      # ...the model says. Below it, the model may call it empty when it is this sure,
    box: float = 0.3        # and the detector isn't this sure of an animal
    frame: float = 0.5      # once a species is in the visit, the model this sure makes a frame its


RULE = Rule()


def nothing_there(species: str, knows_empty: bool, vlm: dict[str, Any] | None, vlm_species: str | None) -> bool:
    """Is the model's name for a frame without any box (detector or movement) worthless? Yes when LM Studio saw no
    animal in it, or when the model never learned Empty, unless LM Studio names the same species there."""
    if vlm and vlm["bird_present"] is not None and vlm_species == "Empty":     # an answer, not a reply we couldn't read
        return True
    return not knows_empty and vlm_species != species


def evidence(db, trace_id: str, canonical: Callable[[str | None], str | None] = lambda n: n) -> list[dict[str, Any]]:
    """One row per answer about an animal in one of the visit's frames: frame, n, by (model or vlm), species,
    confidence, boxed (the detector, not just movement, put a box on it). Clip frames only when there are any, like the
    visit's own answer. Without the model's names for frames that may well be empty (nothing_there)."""
    frames = db.q("SELECT id, kind FROM frames WHERE trace_id=? AND rejected=0", trace_id)
    use = {f["id"] for f in frames if f["kind"] == "clip"} or {f["id"] for f in frames}
    # The latest answer per frame.
    vlm = {r["frame_id"]: dict(r) for r in db.q("""SELECT * FROM suggestions WHERE trace_id=? AND source='vlm'
                                                   AND frame_id IS NOT NULL ORDER BY id""", trace_id)}
    says = {fid: canonical(named(r)) for fid, r in vlm.items()}
    knows_empty = {f"v{m['id']}": "Empty" in json.loads(m["classes"]) for m in db.q("SELECT id, classes FROM models")}
    out = []
    for r in db.q("""SELECT b.*, CASE WHEN b.n=0 THEN d.source ELSE b.source END box,
                            CASE WHEN b.n=0 THEN d.score ELSE b.score END box_score, f.brief
                     FROM frame_birds b JOIN frames f ON f.id=b.frame_id
                     LEFT JOIN detections d ON d.frame_id=b.frame_id
                     WHERE f.trace_id=? AND b.species IS NOT NULL ORDER BY b.frame_id, b.n""", trace_id):
        f = r["frame_id"]
        if f not in use or (r["box"] is None and nothing_there(r["species"], knows_empty.get(r["model"], True),
                                                               vlm.get(f), says.get(f))):
            continue
        out.append({"frame": f, "n": r["n"], "by": "model", "species": r["species"], "confidence": r["confidence"] or 0,
                    "boxed": r["box"] == "owlvit", "brief": r["brief"], "score": r["box_score"] or 0})
    out += [{"frame": fid, "n": 0, "by": "vlm", "species": says[fid], "confidence": r["confidence"] or 0,
             "boxed": False} for fid, r in vlm.items() if fid in use]
    return out


def species_seen(rows: list[dict[str, Any]], classes: list[str] | None = None, rule: Rule = RULE) -> dict[str, dict[str, Any]]:
    """The species with evidence of their own -> {"frames": how many show it, "confidence", "sure": enough to count}.
    `classes` are the species the trained model knows (None: no model)."""
    says = {r["frame"]: r["species"] for r in rows
            if r["by"] == "vlm" and r["confidence"] >= rule.vlm and r["species"] not in NEVER}
    model: dict[str, dict[int, float]] = defaultdict(dict)
    clear = set()
    for r in rows:
        sp, f = r["species"], r["frame"]
        if r["by"] != "model" or sp in NEVER or r["confidence"] < rule.two:
            continue
        if r["n"] == 0 and says.get(f, sp) != sp:      # LM Studio names another animal in this very frame
            continue
        model[sp][f] = max(r["confidence"], model[sp].get(f, 0))
        if r["boxed"] and r["confidence"] >= rule.one:
            clear.add(sp)
    out = {sp: {"frames": len(fs), "confidence": max(fs.values()), "sure": len(fs) >= 2}
           for sp, fs in model.items() if len(fs) >= 2 or sp in clear}
    for sp in set(says.values()) - set(classes or []) - set(out):
        n = sum(s == sp for s in says.values())
        if n >= rule.vlm_new:
            out[sp] = {"frames": n, "confidence": rule.vlm, "sure": False}
    return out


def split(rows: list[dict[str, Any]], species: list[str], main: str, rule: Rule = RULE) -> dict[str, Any]:
    """For Review: {"by_frame": {frame id: the one species it shows}, "also": the others}. Once a species is known to be
    in the visit, a frame needs less evidence to be its. A frame that shows two species isn't in by_frame: it stays with
    the visit's species, and is no training data for the other."""
    shows: dict[int, set[str]] = defaultdict(set)
    for r in rows:
        if r["species"] in species and r["confidence"] >= (rule.frame if r["by"] == "model" else rule.vlm):
            shows[r["frame"]].add(r["species"])
    return {"by_frame": {f: next(iter(s)) for f, s in sorted(shows.items()) if len(s) == 1},
            "also": [s for s in species if s != main]}


def clear_animal(rows: list[dict[str, Any]], rule: Rule = RULE) -> tuple[str, float] | None:
    """The animal the model is surest of, where the detector boxed one: (species, confidence), or None. Also when LM
    Studio names another species there: which one it is may be in doubt, that something was there is not."""
    sure = [(r["confidence"], r["species"]) for r in rows if r["by"] == "model" and r["boxed"]
            and r["species"] not in NEVER and r["confidence"] >= rule.one]
    return max(sure)[::-1] if sure else None


def brief_animal(rows: list[dict[str, Any]], rule: Rule = RULE) -> tuple[str | None, float | None] | None:
    """What a second look at the clip found (secondlook.py): (species, confidence), (None, None) for something that can't
    be named, or None for nothing. It shows a bird that was there for a moment, often only a wing or a blur. The model
    learned Empty from whole empty feeders and calls many of those Empty too, so a big enough change is enough."""
    mine = [r for r in rows if r.get("brief") and r["by"] == "model"]
    named = [(r["confidence"], r["species"]) for r in mine if r["species"] not in NEVER and r["confidence"] >= rule.frame]
    if named:
        return max(named)[::-1]
    doubt = any(r["brief"] >= rule.change or r["species"] != "Empty" or r["confidence"] < rule.empty
                or (r["boxed"] and r["score"] >= rule.box) for r in mine)
    return (None, None) if doubt else None


def add_others(d: dict[str, Any], seen: dict[str, dict[str, Any]], clear: tuple[str, float] | None = None,
               brief: tuple[str | None, float | None] | None = None) -> dict[str, Any]:
    """The visit's decision with "also" (other species that count) and "maybe" (others to suggest in Review).
    Frames that show different things average out to Uncertain, or to Empty when the bird was only there briefly: then
    the species seen best names the visit, or is its guess when it was clear in one frame only. A visit with a clear
    animal (clear_animal) is never the model's Empty: three empty frames outvote a bird that was there for one. Nor is one Empty
    where a second look found something (brief_animal), whoever said so."""
    if seen and (d["source"] == "uncertain" or (d["species"] == "Empty" and d["source"] == "model")):
        lead = max(sorted(seen), key=lambda s: (seen[s]["sure"], seen[s]["frames"], seen[s]["confidence"]))
        conf = round(seen[lead]["confidence"], 3)
        if seen[lead]["sure"]:
            d = {"species": lead, "source": "model", "confidence": conf, "guess": None}
        else:
            d = {"species": "Uncertain", "source": "uncertain", "confidence": conf, "guess": lead}
    if clear and d["species"] == "Empty" and d["source"] == "model":
        d = {"species": "Uncertain", "source": "uncertain", "confidence": round(clear[1], 3), "guess": clear[0]}
    if brief and "Empty" in (d["species"], d["guess"]):
        d = {"species": "Uncertain", "source": "uncertain", "confidence": brief[1], "guess": brief[0]}
    main = d["guess"] if d["source"] == "uncertain" else d["species"]
    others = sorted(s for s in seen if s != main) if main and main != "Empty" else []
    count = [s for s in others if seen[s]["sure"] and d["source"] != "uncertain"]
    return {**d, "also": count, "maybe": [s for s in others if s not in count]}
