"""Is the camera's lens covered (snow, ice, frost, a leaf)? Then a name for what is behind it is a guess, so the station
shows the visit without one (recognition.decide_visit).

There is nothing to train or set up: each camera is compared with its own usual view. A clip's median frame (whatever
moved is gone from it) is cut into COLS x ROWS tiles, and each tile gets two numbers: how strong its edges are and how
bright it is. What sticks to the lens is far out of focus, so the edges behind it disappear. Other things take edges
away too, and differ like this:
- a feeder buried in snow, or snow on the ground, is low in the picture; the top of the view stays sharp;
- a big bird close to the camera is darker than the view it hides, or has light and dark parts. Ice is pale and even;
- a moved camera has edges where there were none.

The usual view (table lens_views) is a running average of those numbers over the clips with a clear lens: no pictures.
A visit gets visits.lens = 1 (covered), 0 (clear) or NULL (can't tell: too dark, or the camera is still new).
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from .frames import AH, OVERLAY_ROWS

LOG = logging.getLogger("unsub.lens")

ROWS, COLS = 8, 10
MIN_CLIPS = 10           # clips of a camera before it can be judged
MEMORY = 20              # the usual view is the average of about this many clips
SEED_CLIPS = 60          # older clips to learn it from, for a camera that has none yet
RELEARN_S = 14 * 86400   # covered this long without a break: more likely the view changed, so learn it again


@dataclass(frozen=True)
class Rule:
    lost: float = 0.35       # a tile with less than this share of its usual edges has lost them
    patch: float = 0.12      # the biggest connected patch of lost tiles, as a share of the picture
    top: float = 0.18        # share of the top three rows' tiles that are lost
    darker: float = -4.0     # brightness against the usual view (log2 x 32): below this something dark is in front
    uneven: float = 8.0      # spread of the brightness inside the lost tiles (same unit)
    all: float = 0.75        # this share of all tiles lost: covered, whatever the brightness
    new: float = 0.1         # share of tiles with edges they never had: the camera was moved
    dark: float = 25.0       # median grey level below which there is nothing to judge


RULE = Rule()


def look(small: np.ndarray) -> dict[str, Any] | None:
    """The tiles of a decoded clip (frames.decode_small): {"edges", "light" (ROWS x COLS), "grey"}."""
    if len(small) == 0:
        return None
    img = np.median(small, axis=0)[int(AH * OVERLAY_ROWS):].astype(np.float32)
    log = np.log2(img + 16) * 32        # so that an edge counts the same in dim and in bright light
    grad = np.abs(np.diff(log, axis=0))[:, :-1] + np.abs(np.diff(log, axis=1))[:-1, :]
    ys = np.linspace(0, grad.shape[0], ROWS + 1).astype(int)
    xs = np.linspace(0, grad.shape[1], COLS + 1).astype(int)

    def tiles(a: np.ndarray, f) -> np.ndarray:
        return np.array([[f(a[ys[i]:ys[i + 1], xs[j]:xs[j + 1]]) for j in range(COLS)] for i in range(ROWS)])
    return {"edges": tiles(grad, lambda t: np.percentile(t, 95)), "light": tiles(log, np.mean), "grey": float(np.median(img))}


def measure(view: dict[str, Any], edges: np.ndarray, light: np.ndarray, rule: Rule = RULE) -> dict[str, float]:
    """How a clip's tiles differ from the camera's usual ones (see Rule for the names)."""
    from scipy import ndimage
    floor = np.median(edges) * 0.5
    usable = edges > floor              # a bare wall has no edges to lose
    ratio = view["edges"] / np.maximum(edges, 1e-3)
    lost = usable & (ratio < rule.lost)
    groups, n = ndimage.label(lost)
    out = {"patch": float(np.bincount(groups.ravel())[1:].max()) / lost.size if n else 0.0,
           "top": float(lost[:3].sum() / max(usable[:3].sum(), 1)), "all": float(lost.sum() / max(usable.sum(), 1)),
           "new": float(((ratio > 1 / rule.lost) & (view["edges"] > floor)).mean()), "darker": 0.0, "uneven": 0.0}
    if n:
        out["darker"] = float(np.median((view["light"] - light)[lost]))
        out["uneven"] = float(np.std(view["light"][lost]))
    return out


def is_covered(m: dict[str, float], rule: Rule = RULE) -> bool:
    if m["new"] >= rule.new or m["patch"] < rule.patch or m["top"] < rule.top:
        return False
    return m["all"] >= rule.all or (m["darker"] > rule.darker and m["uneven"] < rule.uneven)


def check(db, serial: str | None, view: dict[str, Any] | None, now: float | None = None, learn: bool = True) -> int | None:
    """Judge a clip of the camera, and (learn) take a clear one into its usual view. Returns the value for visits.lens."""
    if view is None or not serial or view["grey"] < RULE.dark:
        return None
    now = now or time.time()
    row = db.one("SELECT * FROM lens_views WHERE serial=?", serial)
    n, since = (row["n"], row["covered_since"]) if row else (0, None)
    edges, light = (np.array(json.loads(row[k])) for k in ("edges", "light")) if row else (view["edges"], view["light"])
    lens = None
    if n >= MIN_CLIPS:
        m = measure(view, edges, light)
        lens = int(is_covered(m))
        if lens:
            LOG.info("The lens looks covered: %s", ", ".join(f"{k} {x:.2f}" for k, x in m.items()))
    if not learn:
        return lens
    if lens and now - (since or now) < RELEARN_S:
        with db.tx() as c:
            c.execute("UPDATE lens_views SET covered_since=COALESCE(covered_since, ?) WHERE serial=?", (now, serial))
        return lens
    if lens:
        LOG.info("The lens has looked covered for two weeks: taking this as the camera's new view")
        n, lens = 0, None
    share = max(1 / (n + 1), 1 / MEMORY)
    keep = [json.dumps(np.round(old + share * (cur - old), 2).tolist())
            for old, cur in ((edges, view["edges"]), (light, view["light"]))]
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO lens_views(serial, n, edges, light, covered_since) VALUES (?,?,?,?,NULL)",
                  (serial, n + 1, *keep))
    return lens


def seed(db, image_dir, decode, stop=lambda: False) -> list[str]:
    """Learn the usual view of cameras that have none from their latest clips, oldest first, so that an update made while
    the lens is covered doesn't take that for the usual view. Returns the visits found covered."""
    covered = []
    for cam in db.q("""SELECT DISTINCT serial FROM visits WHERE serial IS NOT NULL AND clip IS NOT NULL
                       AND serial NOT IN (SELECT serial FROM lens_views)"""):
        rows = db.q("""SELECT trace_id, ts, clip FROM visits WHERE serial=? AND clip IS NOT NULL AND excluded=0
                       ORDER BY ts DESC LIMIT ?""", cam["serial"], SEED_CLIPS)
        for v in reversed(rows):
            if stop():
                return covered
            clip = image_dir / v["clip"]
            if not clip.exists():
                continue
            try:
                lens = check(db, cam["serial"], look(decode(clip)), v["ts"])
            except Exception as err:
                LOG.warning("Visit %s: lens check failed: %s", v["trace_id"], err)
                continue
            db.set_visit(v["trace_id"], lens=lens)
            if lens:
                covered.append(v["trace_id"])
        LOG.info("Learned a camera's usual view from %d clip(s)", len(rows))
    return covered
