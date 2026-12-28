"""More than one species in a visit, found frame by frame (birds.py). All data is made up."""
import json
import time
from datetime import date

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from conftest import trace_of
from test_detect_owlvit import FakeTensor, detector
from test_mixed import Sink, mixed_visit
from test_train import CENTRES, DIM, RNG, FakeEmbedder, add_visit, centre, unit
from wbs import birds, feederwatch, main
from wbs.config import settings
from wbs.detect import same_place
from wbs.embed import EmbedWorker, to_blob
from wbs.recognition import Recognizer
from wbs.train import Trainer

CHICKADEE, NUTHATCH, JAY = "Black-capped Chickadee", "White-breasted Nuthatch", "Blue Jay"
CENTRES.setdefault(NUTHATCH, centre(NUTHATCH))


def clear():
    with main.db.tx() as c:
        for t in ("labels", "models", "visits"):
            c.execute(f"DELETE FROM {t}")


@pytest.fixture(scope="module")
def trainer(tmp_path_factory):
    clear()
    main.embed_worker.embedder = FakeEmbedder()
    for i in range(5):
        for s in (CHICKADEE, NUTHATCH, JAY, "Empty"):
            add_visit(f"eb{s[:3]}{i}", s)
    t = Trainer(main.db, main.embed_worker, tmp_path_factory.mktemp("models"))
    t.train()
    yield t
    clear()


def boxed(*frame_ids):
    """The detector boxed a bird in these frames."""
    with main.db.tx() as c:
        c.executemany("""INSERT INTO detections(frame_id, source, label, score, x1, y1, x2, y2, created)
                         VALUES (?,'owlvit','bird',0.5,0.1,0.1,0.3,0.3,0)""", [(f,) for f in frame_ids])


def recognise(trainer, trace):
    trainer.predict_visit(trace)
    rec = Recognizer(settings, main.db, Sink(), canonical=lambda n: n)
    d = rec.recognize(main.db.one("SELECT * FROM visits WHERE trace_id=?", trace))
    return rec, d


def says(trace, frame, species, conf):
    main.db.add_suggestion(trace, frame, "vlm", "m", {"bird_present": species is not None, "species": species,
                                                      "confidence": conf}, "")


def add_other(frame_id, species, n=1):
    """Another animal in a frame, as embed_frame stores it."""
    with main.db.tx() as c:
        c.execute("""INSERT INTO frame_birds(frame_id, n, source, label, score, x1, y1, x2, y2, data)
                     VALUES (?,?,'owlvit','bird',0.5,0.6,0.6,0.8,0.8,?)""",
                  (frame_id, n, to_blob(unit(CENTRES[species] + RNG.normal(scale=0.1, size=DIM)))))


def test_owl_all_returns_each_animal_once(monkeypatch):
    d = detector(monkeypatch)
    boxes = [([0, 0, 40, 40], 0.7), ([2, 2, 38, 42], 0.5), ([10, 5, 25, 15], 0.4),    # one bird, boxed whole and in part
             ([100, 60, 140, 100], 0.3), ([60, 90, 80, 110], 0.15)]                  # a second bird; a weak box
    res = [{"scores": FakeTensor(s for _, s in boxes), "labels": FakeTensor([0] * 5), "boxes": FakeTensor(b for b, _ in boxes)}]
    d._proc.image_processor.post_process_object_detection = lambda *a, **kw: res
    img = Image.new("RGB", (160, 120))
    assert [x["score"] for x in d.owl_all(img)] == [0.7, 0.3] and d.owl(img)["score"] == 0.7
    got = d.find(img, json.dumps([0.01, 0.01, 0.2, 0.3]))             # the moving region is the first bird
    assert got["score"] == 0.7 and [o["source"] for o in got["others"]] == ["owlvit"]
    got = d.find(img, json.dumps([0.4, 0.0, 0.5, 0.1]))               # moving somewhere else: a small bird it missed
    assert [o["source"] for o in got["others"]] == ["owlvit", "motion"]


def test_same_place():
    assert same_place([0, 0, .4, .4], [.1, .1, .2, .2]) and same_place([0, 0, .4, .4], [.05, .05, .45, .45])
    assert not same_place([0, 0, .4, .4], [.3, .3, .7, .7]) and not same_place([0, 0, .1, .1], [.5, .5, .6, .6])


def test_embed_frame_keeps_the_other_animals():
    mine, _ = mixed_visit("ebembed", CHICKADEE, CHICKADEE, n_main=1, n_other=0)
    f = main.db.one("SELECT * FROM frames WHERE id=?", mine[0])
    Image.new("RGB", (200, 100)).save(settings.image_dir / f["path"])

    class Fake:
        others = [{"source": "owlvit", "label": "bird", "score": 0.4, "box": [.6, .6, .8, .8]}]

        def find(self, img, box):
            return {"source": "owlvit", "label": "bird", "score": 0.9, "box": [.1, .1, .3, .3], "others": self.others}

        def embed_image(self, path, crop, img=None):
            return np.zeros((5, DIM), dtype=np.float32)

        def embed_crops(self, img, boxes):
            return np.ones((len(boxes), DIM), dtype=np.float32)

    w = EmbedWorker(settings, main.db, Fake(), detector=Fake())
    for _ in range(2):      # a second pass replaces them
        w.embed_frame(f)
        rows = main.db.q("SELECT * FROM frame_birds WHERE frame_id=?", f["id"])
        assert [(r["n"], r["x1"], len(r["data"])) for r in rows] == [(1, .6, DIM * 4)]
    Fake.others = []
    w.embed_frame(f)
    assert not main.db.q("SELECT 1 FROM frame_birds WHERE frame_id=?", f["id"])


def test_second_species_in_frames_of_its_own(trainer):
    mine, other = mixed_visit("ebtwo", CHICKADEE, NUTHATCH, n_main=4, n_other=2)
    rec, d = recognise(trainer, "ebtwo")
    assert d["species"] == CHICKADEE and d["also"] == [NUTHATCH]
    assert json.loads(main.db.one("SELECT rec_also FROM visits WHERE trace_id='ebtwo'")["rec_also"]) == [NUTHATCH]
    assert rec.best_frame("ebtwo", NUTHATCH)["id"] in other and rec.best_frame("ebtwo", CHICKADEE)["id"] in mine
    sent = [json.loads(p) for t, p in rec.publish.msgs if t.endswith("/last_bird")]
    assert sent[-1]["also"] == [NUTHATCH]
    today = rec.today_summary()
    assert today["by_species"] == {CHICKADEE: 1, NUTHATCH: 1} and today["bird_visits"] == 1
    fw = {s["species"]: s["max"] for s in feederwatch.count(main.db, date.today(), 1)["species"]}
    assert fw[CHICKADEE] == fw[NUTHATCH] == 1
    c = TestClient(main.app)
    v = c.get("/api/visits/ebtwo").json()
    assert v["seen"]["also"] == [NUTHATCH] and v["seen"]["by_frame"][str(other[0])] == NUTHATCH
    assert v["label"] is None                      # suggested, not saved
    listed = lambda q: [x["trace_id"] for x in c.get(f"/api/visits?limit=100&uncertain={q}").json()["visits"]]  # noqa: E731
    assert "ebtwo" in listed("true") and "ebtwo" not in listed("false")      # worth a look before confirming
    tile = next(x for x in c.get("/api/public/day").json()["visits"] if trace_of(x) == "ebtwo")
    assert tile["species"] == CHICKADEE and tile["also"] == [NUTHATCH]
    # A person's label wins, also when it says there was only one species.
    main.db.set_label("ebtwo", CHICKADEE, mine, None, "confirmed")
    tile = next(x for x in c.get("/api/public/day").json()["visits"] if trace_of(x) == "ebtwo")
    assert tile["also"] == [] and c.get("/api/visits/ebtwo").json()["seen"] is None
    assert rec.today_summary()["by_species"] == {CHICKADEE: 1}
    clear_visit("ebtwo")


def clear_visit(trace):
    with main.db.tx() as c:
        c.execute("DELETE FROM labels WHERE trace_id=?", (trace,))
        c.execute("DELETE FROM visits WHERE trace_id=?", (trace,))


def test_seen_in_one_frame_is_only_suggested(trainer):
    mine, other = mixed_visit("ebone", CHICKADEE, NUTHATCH, n_main=4, n_other=1)
    rec, d = recognise(trainer, "ebone")
    assert d["species"] == CHICKADEE and d["also"] == d["maybe"] == []        # no detector box: could be anything
    boxed(*mine, *other)
    rec, d = recognise(trainer, "ebone")
    assert d["species"] == CHICKADEE and d["also"] == [] and d["maybe"] == [NUTHATCH]
    assert main.db.one("SELECT rec_also FROM visits WHERE trace_id='ebone'")["rec_also"] is None
    assert rec.today_summary()["by_species"] == {CHICKADEE: 1}                # not counted until a person confirms it
    v = TestClient(main.app).get("/api/visits/ebone").json()
    assert v["seen"]["also"] == [NUTHATCH] and v["seen"]["by_frame"][str(other[0])] == NUTHATCH
    clear_visit("ebone")


def test_two_species_in_the_same_frames_are_not_tagged(trainer):
    """Neither species gets a frame that shows both: no training data from it for the second one."""
    mine, _ = mixed_visit("ebsame", CHICKADEE, CHICKADEE, n_main=3, n_other=0)
    for f in mine[:2]:
        add_other(f, NUTHATCH)
    trainer.predict_visit("ebsame")
    assert len(main.db.q("SELECT 1 FROM frame_birds WHERE n=1 AND species IS NOT NULL")) == 2     # each named by itself
    with main.db.tx() as c:
        c.execute("UPDATE frame_birds SET species=?, confidence=0.9 WHERE n=1", (NUTHATCH,))
    rec = Recognizer(settings, main.db, Sink(), canonical=lambda n: n)
    d = rec.recognize(main.db.one("SELECT * FROM visits WHERE trace_id='ebsame'"))
    assert d["species"] == CHICKADEE and d["also"] == [NUTHATCH]
    seen = main.review_json(main.db.one("SELECT * FROM visits WHERE trace_id='ebsame'"), main.species_index())["seen"]
    assert seen == {"also": [NUTHATCH], "by_frame": {mine[2]: CHICKADEE}}
    clear_visit("ebsame")


def test_half_and_half_is_named_not_uncertain(trainer):
    mixed_visit("ebhalf", JAY, NUTHATCH, n_main=2, n_other=2)
    _, d = recognise(trainer, "ebhalf")
    assert {d["species"], *d["also"]} == {JAY, NUTHATCH}
    clear_visit("ebhalf")


def test_visits_recognised_before_stay_as_they_were(trainer):
    mixed_visit("ebold", CHICKADEE, NUTHATCH, ts=time.time() - 3 * 86400)
    main.db.set_visit("ebold", rec_species=CHICKADEE, rec_source="model", rec_conf=.9, rec_at=time.time() - 3 * 86400)
    trainer.predict_all()                 # what a nightly retrain does
    Recognizer(settings, main.db, Sink()).refresh()
    assert main.db.one("SELECT rec_also FROM visits WHERE trace_id='ebold'")["rec_also"] is None
    clear_visit("ebold")


def row(frame, species, conf, by="model", n=0, boxed=True):
    return {"frame": frame, "n": n, "by": by, "species": species, "confidence": conf, "boxed": boxed}


def test_rule_needs_good_evidence():
    known, R = [CHICKADEE, NUTHATCH], birds.RULE

    def seen(*rows):
        return {s: x["sure"] for s, x in birds.species_seen([row(1, CHICKADEE, .99), row(9, CHICKADEE, .99), *rows], known).items()}
    alone = {CHICKADEE: True}
    assert seen(row(2, NUTHATCH, R.one - .01)) == alone                                       # one frame, not sure enough
    assert seen(row(2, NUTHATCH, R.one)) == {**alone, NUTHATCH: False}
    assert seen(row(2, NUTHATCH, R.one, boxed=False)) == alone
    assert seen(row(2, NUTHATCH, R.one), row(2, CHICKADEE, .9, by="vlm")) == alone            # LM Studio disagrees
    assert seen(row(2, NUTHATCH, R.two), row(3, NUTHATCH, R.two)) == {**alone, NUTHATCH: True}
    assert seen(row(2, NUTHATCH, R.two), row(2, NUTHATCH, R.two, n=1)) == alone               # two boxes in one frame
    assert seen(row(2, "Empty", 1), row(3, "Unknown bird", 1), row(4, "Empty", 1)) == alone
    new = [row(f, "Northern Cardinal", .9, by="vlm") for f in (2, 3)]                         # the model can't know it
    assert seen(new[0]) == alone and seen(*new) == {**alone, "Northern Cardinal": False}


def test_add_others():
    sure, once = {"frames": 2, "confidence": .9, "sure": True}, {"frames": 1, "confidence": .99, "sure": False}
    d = {"species": JAY, "source": "model", "confidence": .9, "guess": None}
    assert birds.add_others(d, {JAY: sure}) == {**d, "also": [], "maybe": []}
    got = birds.add_others(d, {JAY: sure, NUTHATCH: sure, CHICKADEE: once})
    assert got["species"] == JAY and got["also"] == [NUTHATCH] and got["maybe"] == [CHICKADEE]
    u = {"species": "Uncertain", "source": "uncertain", "confidence": .5, "guess": JAY}
    assert birds.add_others(u, {}) == {**u, "also": [], "maybe": []}
    assert birds.add_others(u, {NUTHATCH: sure})["species"] == NUTHATCH
    e = {"species": "Empty", "source": "model", "confidence": .8, "guess": None}
    got = birds.add_others(e, {NUTHATCH: once})               # a bird there for a moment: ask, don't claim
    assert got["species"] == "Uncertain" and got["guess"] == NUTHATCH and got["also"] == got["maybe"] == []
    m = {"species": "Empty", "source": "lmstudio", "confidence": .9, "guess": None}
    assert birds.add_others(m, {NUTHATCH: sure})["species"] == "Empty"


def test_lmstudio_no_bird_blocks_an_unboxed_frame(trainer):
    """Also for a model that knows Empty. A box, or a reply that couldn't be read, leaves the model's answer."""
    mine, other = mixed_visit("ebveto", CHICKADEE, NUTHATCH, n_main=3, n_other=2)
    boxed(*mine)
    assert recognise(trainer, "ebveto")[1]["also"] == [NUTHATCH]
    main.db.add_suggestion("ebveto", other[0], "vlm", "m", {}, "not JSON")
    assert recognise(trainer, "ebveto")[1]["also"] == [NUTHATCH]
    says("ebveto", other[0], None, .6)
    assert recognise(trainer, "ebveto")[1]["also"] == []
    boxed(other[0])
    assert recognise(trainer, "ebveto")[1]["also"] == [NUTHATCH]
    clear_visit("ebveto")


def test_short_visit_is_not_empty_when_lmstudio_names_another_bird(trainer):
    """One clear bird, then three empty frames that outvote it."""
    (bird,), _ = mixed_visit("ebshort", CHICKADEE, "Empty", n_main=1, n_other=3)
    says("ebshort", bird, NUTHATCH, .92)
    trainer.predict_visit("ebshort")
    with main.db.tx() as c:
        c.execute("UPDATE frame_birds SET confidence=1 WHERE frame_id=?", (bird,))
    rec = Recognizer(settings, main.db, Sink(), canonical=lambda n: n)
    d, model, _ = rec.decide_visit("ebshort")
    assert model["species"] == d["species"] == "Empty"          # nothing boxed: could be anything
    boxed(bird)
    d = rec.recognize(main.db.one("SELECT * FROM visits WHERE trace_id='ebshort'"))
    assert (d["species"], d["guess"], d["also"], d["maybe"]) == ("Uncertain", CHICKADEE, [], [])
    assert rec.today_summary()["by_species"] == {}              # asked, not counted
    assert TestClient(main.app).get("/api/visits/ebshort").json()["best"]["species"] == CHICKADEE
    with main.db.tx() as c:
        c.execute("UPDATE frame_birds SET confidence=0.9 WHERE frame_id=?", (bird,))
    assert rec.decide_visit("ebshort")[0]["species"] == "Empty"       # not sure enough
    clear_visit("ebshort")


def test_clear_animal():
    R = birds.RULE
    assert birds.clear_animal([row(1, CHICKADEE, R.one), row(2, JAY, 1), row(3, "Empty", 1)]) == (JAY, 1)
    assert birds.clear_animal([row(1, JAY, R.one - .01), row(2, JAY, 1, boxed=False), row(3, JAY, 1, by="vlm"),
                               row(4, "Unknown bird", 1)]) is None
    e = {"species": "Empty", "source": "model", "confidence": .9, "guess": None}
    assert birds.add_others(e, {}, (JAY, 1))["guess"] == JAY
    for d in ({**e, "source": "lmstudio"}, {**e, "species": CHICKADEE}):      # only the model's Empty is an average
        assert birds.add_others(d, {}, (JAY, 1))["species"] == d["species"]


# ---- a model that hasn't learned Empty (a new station) -----------------------------
FINCH = "House Finch"
CENTRES.setdefault(FINCH, centre(FINCH))


@pytest.fixture
def no_empty(tmp_path, monkeypatch):
    """A station's first model: two Empty visits aren't enough to learn, so it calls an empty frame a finch."""
    clear()
    main.embed_worker.embedder = FakeEmbedder()
    monkeypatch.setattr(main.embed_worker, "detector", object())      # the station has a detector
    monkeypatch.setitem(CENTRES, "Empty", CENTRES[FINCH] + 0.3 * CENTRES["Empty"])      # an empty feeder looks most like one
    for i in range(5):
        for s in (CHICKADEE, NUTHATCH, FINCH):
            add_visit(f"ne{s[:3]}{i}", s)
    for i in range(2):
        add_visit(f"neEmp{i}", "Empty")
    t = Trainer(main.db, main.embed_worker, tmp_path)
    t.train()
    assert "Empty" not in t.active()[1]["classes"]
    yield t
    clear()


def test_empty_frames_do_not_add_a_species(no_empty):
    """One bird, then three empty frames: they neither outvote it nor become a second species."""
    (bird,), empty = mixed_visit("nebird", CHICKADEE, "Empty", n_main=1, n_other=3)
    boxed(bird)
    says("nebird", bird, NUTHATCH, .7)
    says("nebird", empty[0], None, .75)
    says("nebird", empty[1], None, .65)                 # the third wasn't looked at
    rec, d = recognise(no_empty, "nebird")
    named = [r["species"] for r in main.db.q("SELECT b.species FROM frame_birds b JOIN frames f ON f.id=b.frame_id "
                                              "WHERE f.trace_id='nebird' AND b.confidence>=0.75 ORDER BY f.id")]
    assert named[1:] == [FINCH] * 3                     # the model does say so
    assert (d["species"], d["source"], d["also"], d["maybe"]) == (CHICKADEE, "model", [], [])
    assert rec.today_summary()["by_species"].get(FINCH) is None
    assert TestClient(main.app).get("/api/visits/nebird").json()["seen"] is None


def test_visit_without_a_box_is_not_named_by_that_model(no_empty):
    _, frames = mixed_visit("nenone", CHICKADEE, "Empty", n_main=0, n_other=3)
    rec, d = recognise(no_empty, "nenone")
    assert (d["species"], d["guess"], d["also"], d["maybe"]) == ("Uncertain", None, [], [])
    v = main.db.one("SELECT * FROM visits WHERE trace_id='nenone'")
    assert rec.ready(v, True)                           # the model is done: the visit doesn't wait for it
    says("nenone", frames[0], None, .9)
    d, model, _ = rec.decide_visit("nenone")
    assert d["species"] == "Empty" and d["source"] == "lmstudio" and model is None
    assert no_empty.visit_probs(no_empty.active()[1], "nenone")[1] is None
    card = TestClient(main.app).get("/api/visits/nenone").json()
    assert card["model"]["species"] is None and not card["disagree"]


def test_without_a_detector_that_model_still_answers(no_empty, monkeypatch):
    monkeypatch.setattr(main.embed_worker, "detector", None)          # nothing is ever boxed
    mixed_visit("nenodet", CHICKADEE, CHICKADEE, n_main=3, n_other=0)
    assert recognise(no_empty, "nenodet")[1]["species"] == CHICKADEE


def test_nothing_there():
    no, finch = {"bird_present": 0}, {"bird_present": 1}
    assert birds.nothing_there(FINCH, True, no, "Empty") and birds.nothing_there(FINCH, False, None, None)
    assert birds.nothing_there(FINCH, False, finch, CHICKADEE)        # LM Studio sees a bird, but another one
    assert not birds.nothing_there(FINCH, False, finch, FINCH) and not birds.nothing_there(FINCH, True, None, None)
