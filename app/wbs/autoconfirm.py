"""Confirm sure visits without a person, so To review holds the ones worth a look.

A visit the trained model is sure of, and where LM Studio or BioCLIP names the same bird, is *auto-confirmed*: it leaves
To review for the Auto-confirmed queue. It counts as that species, as it did before. No label is saved for it:
- it isn't training data, so the model never learns from its own answers;
- "Shown without a login: Confirmed visits only" still means that a person has looked;
- it is undone in one press (Back to review), and correcting it there saves a label as anywhere else.

A visit is auto-confirmed only when all of these agree (see sure_named):
- the model names it at `auto_confirm_min` or more, and a second opinion is the same species: LM Studio's answer for the
  visit, or BioCLIP's own (zero-shot, not trained here). LM Studio alone kept back too many close-ups the model had
  right; the model alone would take a bird it never learned for one it knows;
- the detector (OWL-ViT) boxed an animal in one of its frames;
- the species has MIN_VISITS confirmed visits to learn from, and isn't Person, Empty or another catch-all;
- there is no second species, not even a suggested one, the lens wasn't covered, and nobody flagged the visit or asked for its removal.

Each day, `auto_confirm_review_per_day` of the previous day's auto-confirmed visits come back to To review as a *spot
check*, the ones the model was least sure of first, one per species before a second of any. They show how often this is
right, and keep new pictures coming for training.

It shares visits.triage with triage.py: 'auto', 'spot' (picked back for review; 'spot-right' or 'spot-wrong' once labelled) or 'kept' (a person sent it back; never
auto-confirmed again). A visit that no longer passes, because it was flagged, the model answers differently or the
limit went up, returns to To review by itself. So does every one when the setting is turned off.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict

from . import birds
from .species import PRIVATE

LOG = logging.getLogger("unsub.autoconfirm")
MIN_VISITS = 10        # confirmed visits the model must have had of a species before its name is taken unseen
MAX_PER_PASS = 2000
NEVER = {s.lower() for s in (*birds.NEVER, PRIVATE)}


def learned(db) -> set[str]:
    """The species with enough confirmed visits for training."""
    return {r["species"] for r in db.q("""SELECT l.species, COUNT(*) n FROM labels l JOIN visits v USING(trace_id)
                                          WHERE v.excluded=0 AND l.train=1 GROUP BY l.species""")
            if r["n"] >= MIN_VISITS and r["species"].strip().lower() not in NEVER}


def bioclip_name(db, recognizer, trace_id: str) -> str | None:
    """BioCLIP's own answer for the visit, without this station's training (embed.py)."""
    r = db.one("SELECT species FROM suggestions WHERE trace_id=? AND source='bioclip' ORDER BY id DESC", trace_id)
    return recognizer.canonical(r["species"]) if r else None


def spot_result(triage: str | None, was: str | None, label: str) -> str | None:
    """visits.triage after a person labels a visit. `was` is the name it had until now: the station's on a spot check, a
    person's once it was checked. Kept there, since a model trained later may answer differently."""
    if triage == "spot" or (triage == "spot-right" and was != label):
        return "spot-right" if was == label else "spot-wrong"
    return triage


def sure_named(db, recognizer, v, known: set[str], minimum: float) -> bool:
    """True when every signal names the same species for this unconfirmed visit (see the module docstring)."""
    if v["flagged"] is not None or v["removal"] is not None or v["withheld"] or v["excluded"] or v["quiet"] or v["lens"]:
        return False
    d, model, vlm = recognizer.decide_visit(v["trace_id"])
    name = d["species"]
    # rec_species is what the pages, the counts and Home Assistant have: nothing else may be confirmed.
    if d["source"] != "model" or name != v["rec_species"] or name not in known or d["also"] or d["maybe"]:
        return False
    if not model or model["species"] != name or (model["confidence"] or 0) < minimum:
        return False
    if not (vlm and vlm["species"] == name) and bioclip_name(db, recognizer, v["trace_id"]) != name:
        return False
    return db.one("""SELECT 1 FROM detections d JOIN frames f ON f.id=d.frame_id
                     WHERE f.trace_id=? AND f.rejected=0 AND d.source='owlvit'""", v["trace_id"]) is not None


def confirm_sure(db, recognizer, minimum: float, limit: int = MAX_PER_PASS) -> int:
    """Auto-confirm the visits to review that every signal agrees on. Returns how many."""
    known = learned(db)
    rows = db.q("""SELECT v.* FROM visits v LEFT JOIN labels l USING(trace_id)
                   WHERE v.status='prelabelled' AND l.trace_id IS NULL AND v.excluded=0 AND v.triage IS NULL
                     AND v.flagged IS NULL AND v.removal IS NULL AND v.withheld=0 AND v.rec_source='model' AND v.rec_also IS NULL AND v.rec_conf >= ?
                   ORDER BY v.ts DESC LIMIT ?""", minimum, limit)
    sure = [v["trace_id"] for v in rows if sure_named(db, recognizer, v, known, minimum)]
    now = time.time()
    n = 0
    with db.tx() as c:      # unless somebody labelled or flagged it meanwhile
        for t in sure:
            n += c.execute("""UPDATE visits SET triage='auto', triaged=? WHERE trace_id=? AND triage IS NULL
                              AND flagged IS NULL AND removal IS NULL AND trace_id NOT IN (SELECT trace_id FROM labels)""", (now, t)).rowcount
    if n:
        LOG.info("Auto-confirmed %d visit(s) out of To review", n)
    return n


def take_back(db, recognizer, minimum: float, everything: bool = False) -> int:
    """Auto-confirmed visits that don't pass any more go back to To review. Looks at those that were flagged or got a new
    answer since, or at all of them (`everything`: after a start, or when the limit changed)."""
    rows = db.q("""SELECT v.* FROM visits v LEFT JOIN labels l USING(trace_id)
                   WHERE v.triage='auto' AND l.trace_id IS NULL AND (? OR v.flagged IS NOT NULL OR v.removal IS NOT NULL
                     OR EXISTS (SELECT 1 FROM suggestions s WHERE s.trace_id=v.trace_id AND s.created >= v.triaged))""",
                int(everything))
    if not rows:
        return 0
    known = learned(db)
    out = [v["trace_id"] for v in rows if not sure_named(db, recognizer, v, known, minimum)]
    still = {v["trace_id"] for v in rows} - set(out)
    with db.tx() as c:
        c.executemany("UPDATE visits SET triage=NULL, triaged=NULL WHERE trace_id=? AND triage='auto'", [(t,) for t in out])
        # Checked again just now: not at every pass from here on.
        c.executemany("UPDATE visits SET triaged=? WHERE trace_id=? AND triage='auto'", [(time.time(), t) for t in still])
    if out:
        LOG.info("%d auto-confirmed visit(s) no longer sure: back in To review", len(out))
    return len(out)


def pick_spots(candidates: list, n: int) -> list[str]:
    """n trace ids: the least sure visit of each species, then the next of each."""
    by_species: dict[str, list] = defaultdict(list)
    for v in sorted(candidates, key=lambda v: (v["rec_conf"] or 0, v["ts"])):
        by_species[v["rec_species"]].append(v)
    picked: list[str] = []
    while len(picked) < n and any(by_species.values()):
        for s in sorted((s for s in by_species if by_species[s]), key=lambda s: by_species[s][0]["rec_conf"] or 0):
            if len(picked) < n:
                picked.append(by_species[s].pop(0)["trace_id"])
    return picked


def spot_check(db, n: int, start: float, end: float, now: float) -> int:
    """Send `n` of the auto-confirmed visits between start and end back to To review, once. Returns how many."""
    if n <= 0 or db.one("SELECT 1 FROM visits WHERE triage LIKE 'spot%' AND ts >= ? AND ts < ?", start, end):
        return 0
    rows = db.q("""SELECT v.trace_id, v.ts, v.rec_species, v.rec_conf FROM visits v LEFT JOIN labels l USING(trace_id)
                   WHERE v.triage='auto' AND l.trace_id IS NULL AND v.excluded=0 AND v.ts >= ? AND v.ts < ?""", start, end)
    picked = pick_spots(rows, n)
    with db.tx() as c:
        c.executemany("UPDATE visits SET triage='spot', triaged=? WHERE trace_id=?", [(now, t) for t in picked])
    if picked:
        LOG.info("Sent %d of yesterday's auto-confirmed visit(s) back to To review as a spot check", len(picked))
    return len(picked)


def undo_all(db) -> int:
    """Auto-confirming was turned off: every one without a label goes back to To review."""
    with db.tx() as c:
        n = c.execute("""UPDATE visits SET triage=NULL, triaged=NULL WHERE triage='auto'
                         AND trace_id NOT IN (SELECT trace_id FROM labels)""").rowcount
    if n:
        LOG.info("Auto-confirming is off: %d visit(s) are back in To review", n)
    return n


def stats(settings, db) -> dict:
    n = db.one("""SELECT COUNT(*) n FROM visits v LEFT JOIN labels l USING(trace_id)
                  WHERE v.triage='auto' AND l.trace_id IS NULL AND v.excluded=0""")["n"]
    spots = db.one("""SELECT COUNT(*) n, COALESCE(SUM(v.triage='spot-right'), 0) ok FROM visits v JOIN labels l USING(trace_id)
                      WHERE v.triage IN ('spot-right', 'spot-wrong') AND v.excluded=0""")
    return {"on": settings.auto_confirm, "min": settings.auto_confirm_min, "per_day": settings.auto_confirm_review_per_day,
            "confirmed": n, "spots_checked": spots["n"], "spots_right": spots["ok"]}
