"""Snow or ice on the lens (lens.py). The pictures are made up."""
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from scipy import ndimage

from conftest import JPEG
from test_mixed import Sink
from wbs import lens, main
from wbs.collector import Collector
from wbs.config import settings
from wbs.db import DB
from wbs.recognition import Recognizer, nameless

Y, X = np.mgrid[:180, :320]
SCENE = ndimage.gaussian_filter(np.random.default_rng(1).normal(size=(180, 320)), 1.5) * 300 + 110
BLUR = ndimage.gaussian_filter(SCENE, 14)


def clip(img, light=1.0):
    return np.repeat(np.clip(img * light, 0, 255).astype(np.uint8)[None], 6, axis=0)


def disc(cy, cx, ry, rx, soft=5):
    return ndimage.gaussian_filter((((Y - cy) / ry) ** 2 + ((X - cx) / rx) ** 2 < 1).astype(float), soft)


def iced(img=SCENE):
    """Two pale, soft patches: one large to the right, a smaller one top left."""
    m = np.maximum(disc(110, 220, 65, 60), disc(48, 50, 45, 55))
    return img * (1 - m) + (BLUR + 10) * m


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "w.sqlite3")
    for i in range(15):
        assert lens.check(d, "cam", lens.look(clip(SCENE, 0.7 + 0.04 * i))) == (None if i < lens.MIN_CLIPS else 0)
    return d


def judge(db, img, **kw):
    return lens.check(db, "cam", lens.look(clip(img)), **kw)


def test_ice_is_noticed_and_never_becomes_the_usual_view(db):
    for _ in range(40):
        assert judge(db, iced()) == 1
    assert judge(db, SCENE) == 0 and judge(db, iced()) == 1
    assert db.one("SELECT covered_since FROM lens_views")["covered_since"]


def test_whole_lens_covered(db):
    assert judge(db, BLUR * 0.6) == 1


def test_not_a_covered_lens(db):
    top = 95 + 12 * np.sin(X / 40)
    buried = np.where(Y > top, 215, SCENE)                       # snow piled in the feeder: low in the picture
    bird = SCENE * (1 - disc(70, 160, 75, 75, 2)) + 35 * disc(70, 160, 75, 75, 2)          # close, dark, out of focus
    for img in (buried, bird, SCENE * 0.5, np.roll(SCENE, 90, axis=1)):
        assert judge(db, img, learn=False) == 0


def test_too_dark_or_new_or_no_clip_is_unknown(db):
    assert judge(db, SCENE * 0.1) is None
    assert lens.check(db, "other", lens.look(clip(iced()))) is None
    assert lens.look(np.zeros((0, 180, 320), np.uint8)) is None and lens.check(db, "cam", None) is None


def test_a_view_that_stays_changed_is_learned_again(db):
    now = time.time()
    assert judge(db, iced(), now=now) == 1 and judge(db, iced(), now=now + lens.RELEARN_S - 60) == 1
    assert judge(db, iced(), now=now + lens.RELEARN_S + 60) is None
    assert db.one("SELECT n FROM lens_views")["n"] == 1


def test_nameless():
    d = {"species": "Blue Jay", "source": "model", "confidence": 0.99, "guess": None, "also": ["Squirrel"], "maybe": ["X"]}
    assert nameless(d) == {"species": "Unknown bird", "source": "lens", "confidence": None, "guess": None, "also": [], "maybe": []}
    for same in ("Empty", "Person"):
        assert nameless({**d, "species": same})["species"] == same
    assert nameless({**d, "species": "Squirrel"})["species"] == "Uncertain"
    assert nameless({**d, "species": "Uncertain", "source": "uncertain", "guess": "Blue Jay"})["guess"] is None


def visit(trace, species="Blue Jay", covered=1, conf=0.95):
    db = main.db
    db.upsert_visit({"trace_id": trace, "serial": "lenscam", "camera_name": "Cam", "timestamp": time.time() - 60})
    db.set_visit(trace, status="prelabelled", clip=f"{trace}/clip.mp4", lens=covered)
    (settings.image_dir / trace).mkdir(parents=True, exist_ok=True)
    (settings.image_dir / trace / "f.jpg").write_bytes(JPEG)
    f = db.add_frame(trace, "clip", f"{trace}/f.jpg", f"{trace}/f_thumb.jpg", 1.0, 0.5, 640, 360)
    db.add_suggestion(trace, f, "vlm", "m", {"bird_present": species != "Empty", "species": species, "confidence": conf}, "")
    Recognizer(settings, db, Sink(), canonical=lambda n: n).recognize(db.one("SELECT * FROM visits WHERE trace_id=?", trace))
    return db.one("SELECT * FROM visits WHERE trace_id=?", trace), f


@pytest.fixture
def tidy():
    yield
    with main.db.tx() as c:
        c.execute("DELETE FROM visits WHERE serial='lenscam'")
        c.execute("DELETE FROM feeders WHERE serial='lenscam'")


def test_a_covered_visit_shows_without_a_name(tidy):
    v, f = visit("lensjay")
    assert (v["rec_species"], v["rec_source"], v["rec_guess"]) == ("Unknown bird", "lens", None)
    visit("lensempty", "Empty")
    visit("lensclear", "Blue Jay", covered=0)
    c = TestClient(main.app)
    shown = {x["id"]: x for x in c.get("/api/public/day").json()["visits"]}
    mine = shown[v["pid"]]
    assert mine["species"] == "Mystery bird" and mine["lens"] and mine["poster"] and "Jay" not in str(mine)
    assert len(shown) == 2 and sum(x["lens"] for x in shown.values()) == 1        # Empty stays off the page
    card = next(x for x in c.get("/api/visits?queue=review").json()["visits"] if x["trace_id"] == "lensjay")
    assert card["nameless"] and card["best"]["species"] == "Unknown bird" and "Jay" not in str(card)
    # A person who can tell the bird wins.
    r = c.post("/api/visits/lensjay/label", json={"species": "Blue Jay", "frame_ids": [f], "train": False})
    assert r.status_code == 200, r.text
    mine = next(x for x in c.get("/api/public/day").json()["visits"] if x["id"] == v["pid"])
    assert mine["species"] == "Blue Jay" and not mine["lens"]


def test_the_clip_name_has_no_guess_when_the_lens_was_covered(tidy):
    c = TestClient(main.app)

    def name(trace):
        (settings.image_dir / trace / "clip.mp4").write_bytes(b"x")
        v = c.get(f"/api/visits/{trace}").json()
        r = c.get(v["clip_href"])
        assert r.status_code == 200 and v["clip_name"] in r.headers["content-disposition"]
        return v["clip_name"].split("_", 2)[2]
    v, f = visit("lensunsure", conf=0.4)
    assert v["rec_species"] == "Uncertain" and name("lensunsure") == "unidentified.mp4"
    visit("lensbird")
    assert name("lensbird") == "unknown-bird.mp4"
    visit("lensempty2", "Empty")
    assert name("lensempty2") == "empty.mp4"
    visit("lensoff", covered=0, conf=0.4)
    assert name("lensoff") == "blue-jay.mp4"                      # a clear lens keeps the best guess
    main.db.set_visit("lensunsure", rec_species=None, rec_source=None)
    assert name("lensunsure") == "unidentified.mp4"               # not recognised yet
    c.post("/api/visits/lensunsure/label", json={"species": "Blue Jay", "frame_ids": [f], "train": False})
    assert name("lensunsure") == "blue-jay.mp4"                   # a person's name counts


def test_an_update_learns_from_the_clips_already_here(monkeypatch, tmp_path):
    db = DB(tmp_path / "s.sqlite3")
    monkeypatch.setattr(settings, "image_dir", tmp_path)
    for i in range(20):
        db.upsert_visit({"trace_id": f"s{i}", "serial": "cam", "timestamp": 1000.0 + i})
        db.set_visit(f"s{i}", clip=f"{i}.mp4")
        (tmp_path / f"{i}.mp4").write_bytes(b"x")
    monkeypatch.setattr("wbs.frames.decode_small", lambda p: clip(iced() if int(p.stem) >= 17 else SCENE))
    col, told = Collector(settings, db), []
    col.on_covered = told.append
    col.seed_lens()
    assert told == ["s17", "s18", "s19"] and db.one("SELECT lens FROM visits WHERE trace_id='s16'")["lens"] == 0
    col.seed_lens()
    assert len(told) == 3       # once per camera
