"""A second look at a clip that seems empty: was something there that none of its frames shows?

The frame picker (frames.py) looks at two moments a second. Many birds stay for less: they take a seed and leave as
the clip starts, or land as it ends. Such a clip was filed as "nothing moved", or its frames were all of an empty
feeder. So before a visit counts as Empty, every frame of the clip is compared with the clip's median (its usual view),
and the clearest moment where something is in front of it becomes one more frame of the visit (frames.brief > 0). That
goes through the detector, the trained model and LM Studio like any other; birds.brief_animal says what it means.

Only visits that would be Empty get this, once, so other visits take no longer.
"""

from __future__ import annotations

import logging
import math
import re
import subprocess
import time
from bisect import bisect_left
from pathlib import Path

import numpy as np

from . import frames as framelib
from .frames import AH, AW, CHANGE_THRESHOLD, GLOBAL_CHANGE, OVERLAY_ROWS, QUIET_BLOB

LOG = logging.getLogger("unsub.secondlook")
# The camera's date and time (share of the height and width). Only this: birds do show in the rest of the top strip.
STAMP = (0.03, 0.10, 0.02, 0.29)      # top, bottom, left, right


def every_frame(clip: Path) -> tuple[np.ndarray, list[float]]:
    """All frames, small and grey, and when each one shows (seconds into the clip, as cut() counts them)."""
    out = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-nostdin", "-i", str(clip), "-an", "-fps_mode", "passthrough",
                          "-vf", f"scale={AW}:{AH},format=gray,showinfo=checksum=0", "-f", "rawvideo", "-"],
                         capture_output=True, timeout=300, check=True)
    n = len(out.stdout) // (AW * AH)
    small = np.frombuffer(out.stdout[: n * AW * AH], dtype=np.uint8).reshape(n, AH, AW)
    times = [float(x) for x in re.findall(rb" pts_time:(-?[0-9.]+)", out.stderr)]
    if len(times) != n:      # a frame without a time somewhere: close enough
        times = list(np.linspace(0, framelib.last_frame_time(clip), n))
    return small, times


def clearest(small: np.ndarray) -> tuple[int, float, list[float]] | None:
    """(index, share of the picture, box in 0..1) of the clearest moment with something in front of the usual view:
    the biggest changed region, sharp frames first. None when nothing is as big as the smallest bird."""
    from scipy import ndimage
    if len(small) < 3:
        return None
    top = int(AH * OVERLAY_ROWS)

    def level(img: np.ndarray) -> np.ndarray:      # without the frame's overall brightness, as in score_frames
        return img.astype(np.int16) - int(np.median(img[top:]))
    usual = np.median([level(f) for f in small[:: max(1, len(small) // 60)]], axis=0)
    y1, y2, x1, x2 = (int(a * b) for a, b in zip(STAMP, (AH, AH, AW, AW)))
    found = []
    for i, f in enumerate(small):
        mask = np.abs(level(f) - usual) > CHANGE_THRESHOLD
        mask[y1:y2, x1:x2] = False
        if not QUIET_BLOB <= mask.mean() <= GLOBAL_CHANGE:       # nothing, or the camera itself
            continue
        lab, n = ndimage.label(ndimage.binary_opening(mask))
        if not n:
            continue
        sizes = np.bincount(lab.ravel())[1:]
        share = float(sizes.max()) / mask.size
        if share >= QUIET_BLOB:
            ys, xs = np.where(lab == int(sizes.argmax()) + 1)
            found.append((share * math.sqrt(framelib.sharpness(f[top:])), i, share,
                          [round(float(v), 4) for v in (xs.min() / AW, ys.min() / AH, (xs.max() + 1) / AW, (ys.max() + 1) / AH)]))
    return max(found)[1:] if found else None


def cut_frame(clip: Path, i: int, full: Path, thumb: Path) -> None:
    """The clip's frame number i as pictures. By its number, not its time: a bird can be gone one frame later."""
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(clip), "-filter_complex",
                    f"[0:v]select=eq(n\\,{i}),split[a][b];[b]scale=480:-2[c]",
                    "-map", "[a]", "-fps_mode", "passthrough", "-frames:v", "1", "-q:v", "2", str(full),
                    "-map", "[c]", "-fps_mode", "passthrough", "-frames:v", "1", "-q:v", "2", str(thumb)],
                   capture_output=True, timeout=300, check=True)


def add(db, image_dir: Path, trace: str, clip: Path, i: int, t: float, like, box: list[float], score: float) -> int | None:
    name = f"f{int(round(t * 100)):05d}b"
    full, thumb = clip.parent / f"{name}.jpg", clip.parent / f"{name}_thumb.jpg"
    cut_frame(clip, i, full, thumb)
    if not full.exists():
        return None
    return db.add_frame(trace, "clip", str(full.relative_to(image_dir)), str(thumb.relative_to(image_dir)), t,
                        round(score, 5), like["width"], like["height"], box)


def look(db, image_dir: Path, trace: str) -> int | None:
    """Add the clearest moment to the visit as a frame, or mark the one it has of it. Returns the frame's id, or None.
    Each visit gets this once (visits.looked). Never raises: without a second look a visit is as it was."""
    v = db.one("SELECT clip, looked FROM visits WHERE trace_id=?", trace)
    if not v or v["looked"] is not None:
        return None
    try:
        # A visit that is still being collected has no clip in its row yet, but it does have frames next to it.
        f = db.one("SELECT path, width, height FROM frames WHERE trace_id=? AND kind='clip' AND rejected=0 LIMIT 1", trace)
        clip = image_dir / v["clip"] if v["clip"] else f and (image_dir / f["path"]).parent / "clip.mp4"
        if not f or not clip or not clip.exists():
            return None
        db.set_visit(trace, looked=time.time())
        small, times = every_frame(clip)
        got = clearest(small)
        if not got:
            return None
        i, share, box = got
        t = math.floor(times[i] * 100 + 1e-6) / 100
        shown = db.q("SELECT id, t, score FROM frames WHERE trace_id=? AND kind='clip' AND rejected=0 AND t IS NOT NULL", trace)
        same = next((r["id"] for r in shown if bisect_left(times, r["t"] - .001) == i), None)      # cut() took the first at or after t
        fid = same or add(db, image_dir, trace, clip, i, t, f, box,
                          share + max((r["score"] or 0 for r in shown), default=0))       # the visit's best frame
        if fid is None:
            return None
        with db.tx() as c:
            c.execute("UPDATE frames SET brief=? WHERE id=?", (round(share, 5), fid))
        LOG.info("Visit %s: a second look found something at %.2f s (%.1f%% of the picture)", trace, t, share * 100)
        return fid
    except Exception as err:
        LOG.warning("Visit %s: second look failed: %s", trace, err)
        return None
