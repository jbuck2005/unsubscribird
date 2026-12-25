"""Find the bird in a frame so the classifier can look at a crop instead of the whole feeder scene.

1. OWL-ViT (open-vocabulary detector, "a photo of a bird" / "a photo of a squirrel") on CPU, ~1 s per frame.
   In testing on feeder frames: finds Blue Jays reliably (also close-ups that a COCO detector called
   "person"), misses small birds like chickadees.
2. If it finds nothing, the largest moving region of the frame (computed by the frame picker) - that catches
   small birds that come and go; it can't see a bird that sits still for the whole clip, which OWL-ViT does.
(OWLv2 found the chickadee too but took 24 s per frame on a desktop CPU.)
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

from .config import env

LOG = logging.getLogger("unsub.detect")
OWL_ID = "google/owlvit-base-patch32"
QUERIES = ["a photo of a bird", "a photo of a squirrel"]
LABELS = ["bird", "squirrel"]
MIN_SCORE = 0.12
# A second animal in the same frame: surer than the best one has to be, since weak boxes are often a perch or a shadow.
OTHER_MIN_SCORE = 0.2
MAX_OTHERS = 3


def square_crop_box(box: list[float], width: int, height: int, margin: float = 0.3) -> tuple[int, int, int, int]:
    """Normalised [x1,y1,x2,y2] -> a square pixel box around it with a margin, kept inside the image."""
    x1, y1, x2, y2 = box[0] * width, box[1] * height, box[2] * width, box[3] * height
    side = max(x2 - x1, y2 - y1) * (1 + margin)
    side = max(min(side, min(width, height)), 32)
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    left = min(max(cx - side / 2, 0), width - side)
    top = min(max(cy - side / 2, 0), height - side)
    return int(left), int(top), int(left + side), int(top + side)


def same_place(a: list[float], b: list[float]) -> bool:
    """Do two boxes frame the same animal? They overlap a lot, or one sits mostly inside the other (a bird's head)."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return False
    area = [(x[2] - x[0]) * (x[3] - x[1]) for x in (a, b)]
    return w * h > 0.4 * (sum(area) - w * h) or w * h > 0.6 * min(area)


class Detector:
    def __init__(self) -> None:
        self._model = None
        self._lock = threading.Lock()

    def _load(self) -> None:
        if self._model is None:
            from transformers import OwlViTForObjectDetection, OwlViTProcessor
            t = time.time()
            # UNSUB_OWL_REVISION pins the model files to one commit of the Hugging Face repo, so an upstream change
            # to the model can't change detection silently. Empty = the newest files.
            kw = {"revision": rev} if (rev := env("UNSUB_OWL_REVISION")) else {}
            self._proc = OwlViTProcessor.from_pretrained(OWL_ID, **kw)
            self._model = OwlViTForObjectDetection.from_pretrained(OWL_ID, **kw).eval()
            commit = getattr(self._model.config, "_commit_hash", None) or rev or "unknown"
            LOG.info("OWL-ViT loaded in %.0fs (model revision %s)", time.time() - t, commit)

    def owl(self, img) -> dict[str, Any] | None:
        """Best bird/squirrel box as {'label','score','box' (normalised)} or None."""
        found = self.owl_all(img)
        return found[0] if found else None

    def owl_all(self, img) -> list[dict[str, Any]]:
        """Every bird/squirrel in the picture, surest first, one box per animal. Costs the same as one box: the model
        looks at the whole picture once either way."""
        import torch
        with self._lock:
            self._load()
            inputs = self._proc(text=[QUERIES], images=img, return_tensors="pt")
            with torch.no_grad():
                out = self._model(**inputs)
            # The image processor's method exists in transformers 4 and 5; the processor's own
            # post_process_object_detection was removed in 5 (renamed post_process_grounded_object_detection).
            res = self._proc.image_processor.post_process_object_detection(
                out, threshold=MIN_SCORE, target_sizes=torch.tensor([img.size[::-1]]))[0]
        w, h = img.size
        scores = [float(s) for s in res["scores"]]
        out: list[dict[str, Any]] = []
        for i in sorted(range(len(scores)), key=lambda i: -scores[i]):
            if out and (scores[i] < OTHER_MIN_SCORE or len(out) > MAX_OTHERS):
                break
            x1, y1, x2, y2 = [float(v) for v in res["boxes"][i]]
            box = [max(0.0, x1 / w), max(0.0, y1 / h), min(1.0, x2 / w), min(1.0, y2 / h)]
            if not any(same_place(box, d["box"]) for d in out):
                out.append({"label": LABELS[int(res["labels"][i])], "score": round(scores[i], 3), "box": box})
        return out

    def find(self, img, motion_box_json: str | None) -> dict[str, Any] | None:
        """The frame's main animal, with any "others" in the same frame: more OWL-ViT boxes, and a moving region
        away from all of them (a small bird OWL-ViT missed beside a big one)."""
        found = [{**d, "source": "owlvit"} for d in self.owl_all(img)]
        if motion_box_json:
            box = json.loads(motion_box_json)
            if not any(same_place(box, d["box"]) for d in found):
                found.append({"label": None, "score": None, "box": box, "source": "motion"})
        return {**found[0], "others": found[1:]} if found else None
